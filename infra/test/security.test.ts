import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import * as path from "node:path";
import { App } from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import { VdvcStack, baseModelId, fallbackProfile, type VdvcStackProps } from "../lib/vdvc-stack";

const ctx = JSON.parse(readFileSync(path.join(__dirname, "..", "cdk.json"), "utf8")).context;

function stackWith(extra: Record<string, unknown> = {}, id = "TestStack") {
  const c = { ...ctx, ...extra };
  const props: VdvcStackProps = {
    env: { region: "ap-south-1" },
    ccuId: c.ccuId,
    bedrockRegion: c.bedrockRegion,
    sonicModelId: c.sonicModelId,
    sonicVoiceId: c.sonicVoiceId,
    reasonerModelId: c.reasonerModelId,
    reasonerFallbackModelId: c.reasonerFallbackModelId,
    instanceType: c.instanceType,
    gatewayInstanceType: c.gatewayInstanceType,
    instanceAz: c.instanceAz,
    retainData: false,
    cognitoPlus: c.cognitoPlus as boolean,
    mfaRequired: c.mfaRequired as boolean,
    natGateway: c.natGateway as boolean,
    canUiAllowedCidr: (c.canUiAllowedCidr as string) ?? "",
  };
  return new VdvcStack(new App({ context: c }), id, props);
}

// Personal-account profile (the defaults in cdk.json) and the hardened profile.
const personal = Template.fromStack(stackWith());
const hardened = Template.fromStack(stackWith({ natGateway: true, cognitoPlus: true }, "HardenedStack"));
const text = JSON.stringify(personal.toJSON());

test("v2: no web front end, Lambda, API Gateway, IoT Core, DynamoDB or Transcribe", () => {
  // The only Lambda is CDK's own handler that strips the VPC default security group rules.
  assert.deepEqual(Object.keys(personal.findResources("AWS::Lambda::Function")).map((k) => k.startsWith("CustomVpcRestrictDefaultSG")), [true]);
  for (const type of ["AWS::CloudFront::Distribution", "AWS::ApiGatewayV2::Api", "AWS::IoT::Thing", "AWS::IoT::Policy", "AWS::DynamoDB::GlobalTable", "AWS::WAFv2::WebACL"]) {
    assert.equal(Object.keys(personal.findResources(type)).length, 0, type);
  }
  assert.ok(!text.includes("transcribe:"));
});

test("two KVS signaling channels, gateway is the only master", () => {
  assert.equal(Object.keys(personal.findResources("AWS::KinesisVideo::SignalingChannel")).length, 2);
  const roles = personal.findResources("AWS::IAM::Policy");
  const masters = Object.entries(roles).filter(([, p]) => JSON.stringify(p).includes("kinesisvideo:ConnectAsMaster"));
  assert.equal(masters.length, 1);
  assert.ok(masters[0][0].startsWith("GatewayInstanceRole"));
});

test("phone identity can only be a viewer on the voice channel", () => {
  const policies = personal.findResources("AWS::IAM::Policy");
  const app = Object.entries(policies).find(([k]) => k.startsWith("AppViewerRole"))![1];
  const stmts = app.Properties.PolicyDocument.Statement;
  assert.equal(stmts.length, 1);
  assert.ok(stmts[0].Action.includes("kinesisvideo:ConnectAsViewer"));
  assert.ok(!JSON.stringify(stmts).includes("ConnectAsMaster") && !JSON.stringify(stmts).includes("bedrock"));
  assert.deepEqual(stmts[0].Resource, { "Fn::GetAtt": ["VoiceChannel", "Arn"] });
  const ccu = Object.entries(policies).find(([k]) => k.startsWith("CcuInstanceRole"))![1];
  assert.ok(JSON.stringify(ccu).includes('"VehicleChannel"') && !JSON.stringify(ccu).includes('"VoiceChannel"'));
});

test("Bedrock: Nova 2 Sonic bidirectional stream in the Bedrock region, reasoner InvokeModel only", () => {
  assert.ok(text.includes(`bedrock:${ctx.bedrockRegion}::foundation-model/${ctx.sonicModelId}`));
  assert.ok(text.includes("bedrock:InvokeModelWithBidirectionalStream"));
  assert.ok(text.includes(`inference-profile/${ctx.reasonerModelId}`));
  assert.ok(text.includes(`inference-profile/${fallbackProfile(ctx.bedrockRegion)}`));
  assert.ok(!text.includes('"bedrock:*"'));
  assert.equal(baseModelId("global.anthropic.claude-sonnet-4-6"), "anthropic.claude-sonnet-4-6");
  assert.equal(baseModelId("amazon.nova-2-sonic-v1:0"), "amazon.nova-2-sonic-v1:0");
  assert.equal(fallbackProfile("eu-north-1"), "eu.amazon.nova-lite-v1:0");
});

test("personal profile: no NAT gateway, public IPs but no inbound rules, IMDSv2, MFA", () => {
  assert.equal(Object.keys(personal.findResources("AWS::EC2::NatGateway")).length, 0);
  assert.equal(Object.keys(personal.findResources("AWS::EC2::EIP")).length, 0);
  const instances = Object.values(personal.findResources("AWS::EC2::Instance"));
  assert.equal(instances.length, 2);
  for (const i of instances) {
    assert.equal(i.Properties.MetadataOptions.HttpTokens, "required");
    assert.equal(i.Properties.MetadataOptions.HttpPutResponseHopLimit, 1);
    assert.equal(i.Properties.NetworkInterfaces[0].AssociatePublicIpAddress, true);
    assert.equal(i.Properties.BlockDeviceMappings[0].Ebs.Encrypted, true);
    assert.match(i.Properties.InstanceType, /^t4g\./);
  }
  for (const sg of Object.values(personal.findResources("AWS::EC2::SecurityGroup"))) {
    assert.equal(sg.Properties.SecurityGroupIngress, undefined);
    assert.ok(!(sg.Properties.SecurityGroupEgress ?? []).some((r: { IpProtocol: string }) => r.IpProtocol === "-1"), "no allow-all egress");
  }
  personal.hasResourceProperties("AWS::Cognito::UserPool", { MfaConfiguration: "ON", AdminCreateUserConfig: { AllowAdminCreateUserOnly: true } });
  personal.hasResourceProperties("AWS::Cognito::IdentityPool", { AllowUnauthenticatedIdentities: false });
});

test("hardened profile: private subnets, Plus tier with threat protection", () => {
  hardened.hasResourceProperties("AWS::EC2::Instance", { NetworkInterfaces: [Match.objectLike({ AssociatePublicIpAddress: false })] });
  hardened.hasResourceProperties("AWS::Cognito::UserPool", { UserPoolTier: "PLUS", UserPoolAddOns: { AdvancedSecurityMode: "ENFORCED" } });
});

test("app client: no secret, password flow over TLS, refresh token for in-car start", () => {
  personal.hasResourceProperties("AWS::Cognito::UserPoolClient", {
    GenerateSecret: false,
    ExplicitAuthFlows: Match.arrayWith(["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]),
    PreventUserExistenceErrors: "ENABLED",
    EnableTokenRevocation: true,
  });
  personal.hasOutput("AppConfig", {});
});

test("user pool keeps its v1 logical id (existing users and TOTP survive the upgrade)", () => {
  assert.deepEqual(Object.keys(personal.findResources("AWS::Cognito::UserPool")), ["Users0A0EEA89"]);
  assert.ok(Object.keys(personal.findResources("AWS::Cognito::IdentityPool")).includes("IdentityPool"));
});

test("personal profile uses its own CDK bootstrap qualifier", () => {
  assert.equal(ctx["@aws-cdk/core:bootstrapQualifier"], "vdvc");
  assert.ok(text.includes("/cdk-bootstrap/vdvc/version"));
});

test("direct CAN UI: port 8080 open to the given /32 only, password mode, URL output", () => {
  const tpl = Template.fromStack(stackWith({ canUiAllowedCidr: "203.0.113.7/32" }, "CanUiStack"));
  const ingress = Object.values(tpl.findResources("AWS::EC2::SecurityGroup")).flatMap((sg) => sg.Properties.SecurityGroupIngress ?? []);
  assert.deepEqual(ingress.map((r: { CidrIp: string; FromPort: number; ToPort: number }) => [r.CidrIp, r.FromPort, r.ToPort]), [["203.0.113.7/32", 8080, 8080]]);
  assert.ok(JSON.stringify(tpl.toJSON()).includes("--can-ui-public"));
  tpl.hasOutput("CanUiUrl", {});
});

test("direct CAN UI: rejects open-to-the-world and NAT mode; ids are validated", () => {
  assert.throws(() => stackWith({ canUiAllowedCidr: "0.0.0.0/0" }, "A"), /between \/24 and \/32/);
  assert.throws(() => stackWith({ canUiAllowedCidr: "999.1.1.1/32" }, "B"), /IPv4 CIDR/);
  assert.throws(() => stackWith({ canUiAllowedCidr: "203.0.113.7/32", natGateway: true }, "C"), /natGateway=false/);
  assert.throws(() => stackWith({ ccuId: "ccu; rm -rf /" }, "D"), /unexpected characters/);
});

test("security group rule descriptions only use characters EC2 accepts", () => {
  // EC2: < 256 chars from a-zA-Z0-9. _-:/()#,@[]+=&;{}!$*
  const allowed = /^[a-zA-Z0-9. _\-:/()#,@\[\]+=&;{}!$*]{0,255}$/;
  for (const tpl of [Template.fromStack(stackWith({ canUiAllowedCidr: "203.0.113.7/32" }, "E")), personal, hardened]) {
    for (const sg of Object.values(tpl.findResources("AWS::EC2::SecurityGroup"))) {
      for (const rule of [...(sg.Properties.SecurityGroupIngress ?? []), ...(sg.Properties.SecurityGroupEgress ?? [])]) {
        if (rule.Description !== undefined) assert.match(rule.Description, allowed, `invalid rule description: ${rule.Description}`);
      }
      assert.match(sg.Properties.GroupDescription, allowed);
    }
  }
});

test("instances go to the configured availability zone (capacity workaround)", () => {
  const subnets = personal.findResources("AWS::EC2::Subnet");
  const azOf = (ref: { Ref: string }) => subnets[ref.Ref].Properties.AvailabilityZone;
  for (const i of Object.values(personal.findResources("AWS::EC2::Instance"))) {
    assert.equal(azOf(i.Properties.NetworkInterfaces[0].SubnetId), "ap-south-1b");
  }
  const a = Template.fromStack(stackWith({ instanceAz: "ap-south-1a" }, "AzA"));
  for (const i of Object.values(a.findResources("AWS::EC2::Instance"))) {
    assert.equal(a.findResources("AWS::EC2::Subnet")[i.Properties.NetworkInterfaces[0].SubnetId.Ref].Properties.AvailabilityZone, "ap-south-1a");
  }
  assert.throws(() => stackWith({ instanceAz: "c" }, "AzC"), /instanceAz must be/);
});
