import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import * as path from "node:path";
import { App } from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import { VdvcStack } from "../lib/vdvc-stack";

// Same feature flags as the real app (cdk.json)
const app = new App({ context: JSON.parse(readFileSync(path.join(__dirname, "..", "cdk.json"), "utf8")).context });
const stack = new VdvcStack(app, "TestStack", {
  env: { region: "ap-south-1" },
  ccuThingName: "ccu-sim-01",
  bedrockModelId: "test-model",
  interpreter: "bedrock",
  languageCode: "en-US",
  instanceType: "t4g.small",
  allowLocalhostCors: false,
  enableIotLogging: true,
  retainData: false,
  cognitoPlus: true,
  mfaRequired: true,
  natGateway: true,
});
const t = Template.fromStack(stack);

// Personal-account profile (the defaults in cdk.json): no NAT, no WAF, Essentials tier, IoT logging untouched.
const ctx = JSON.parse(readFileSync(path.join(__dirname, "..", "cdk.json"), "utf8")).context;
const personalApp = new App({ context: ctx });
const personal = Template.fromStack(
  new VdvcStack(personalApp, "PersonalStack", {
    env: { region: "ap-south-1" },
    ccuThingName: ctx.ccuThingName,
    bedrockModelId: ctx.bedrockModelId,
    interpreter: ctx.interpreter,
    languageCode: ctx.languageCode,
    instanceType: ctx.instanceType,
    allowLocalhostCors: false,
    enableIotLogging: ctx.enableIotLogging,
    retainData: false,
    cognitoPlus: ctx.cognitoPlus,
    mfaRequired: ctx.mfaRequired,
    natGateway: ctx.natGateway,
  }),
);

test("personal profile: no NAT gateway, no account-wide IoT logging, Bedrock limited to InvokeModel", () => {
  assert.equal(Object.keys(personal.findResources("AWS::EC2::NatGateway")).length, 0);
  assert.equal(Object.keys(personal.findResources("AWS::EC2::EIP")).length, 0);
  assert.equal(Object.keys(personal.findResources("AWS::IoT::Logging")).length, 0);
  const text = JSON.stringify(personal.toJSON());
  assert.ok(!text.includes('"bedrock:*"'));
  if (ctx.bedrockModelId) {
    assert.ok(text.includes("bedrock:InvokeModel"));
    assert.ok(text.includes(`inference-profile/${ctx.bedrockModelId}`));
  } else {
    assert.ok(!text.includes("bedrock:InvokeModel"));
  }
});

test("personal profile: CCU has a public IP but still no inbound rules, IMDSv2 and MFA", () => {
  personal.hasResourceProperties("AWS::EC2::Instance", {
    MetadataOptions: { HttpTokens: "required" },
    NetworkInterfaces: [Match.objectLike({ AssociatePublicIpAddress: true })],
  });
  for (const sg of Object.values(personal.findResources("AWS::EC2::SecurityGroup"))) {
    assert.equal(sg.Properties.SecurityGroupIngress, undefined);
  }
  personal.hasResourceProperties("AWS::Cognito::UserPool", { MfaConfiguration: "ON" });
});

test("personal profile uses its own CDK bootstrap qualifier", () => {
  assert.equal(ctx["@aws-cdk/core:bootstrapQualifier"], "vdvc");
  assert.ok(JSON.stringify(personal.toJSON()).includes("/cdk-bootstrap/vdvc/version"));
});

test("CCU security group has no inbound rules", () => {
  for (const sg of Object.values(t.findResources("AWS::EC2::SecurityGroup"))) {
    assert.equal(sg.Properties.SecurityGroupIngress, undefined);
  }
});

test("CCU instance: IMDSv2 required, no public IP, encrypted volume, Graviton", () => {
  t.hasResourceProperties("AWS::EC2::Instance", {
    InstanceType: "t4g.small",
    MetadataOptions: { HttpTokens: "required" },
    BlockDeviceMappings: [Match.objectLike({ Ebs: Match.objectLike({ Encrypted: true }) })],
    NetworkInterfaces: [Match.objectLike({ AssociatePublicIpAddress: false })],
  });
});

test("Buckets block all public access and enforce TLS", () => {
  t.allResourcesProperties("AWS::S3::Bucket", {
    PublicAccessBlockConfiguration: { BlockPublicAcls: true, BlockPublicPolicy: true, IgnorePublicAcls: true, RestrictPublicBuckets: true },
  });
  const policies = Object.values(t.findResources("AWS::S3::BucketPolicy"));
  assert.ok(policies.every((p) => JSON.stringify(p).includes("aws:SecureTransport")));
});

test("Identity pool allows no guest access", () => {
  t.hasResourceProperties("AWS::Cognito::IdentityPool", { AllowUnauthenticatedIdentities: false });
  t.hasResourceProperties("AWS::Cognito::UserPool", {
    AdminCreateUserConfig: { AllowAdminCreateUserOnly: true },
    MfaConfiguration: "ON",
    UserPoolTier: "PLUS",
    UserPoolAddOns: { AdvancedSecurityMode: "ENFORCED" },
  });
});

test("IoT policy is scoped to the thing's own topics (no wildcards)", () => {
  const policy = Object.values(t.findResources("AWS::IoT::Policy"))[0];
  const text = JSON.stringify(policy.Properties.PolicyDocument);
  assert.ok(!text.includes('"iot:*"'));
  assert.ok(!/topic(filter)?\/#|topic\/\*/.test(text));
  assert.ok(text.includes("${iot:Connection.Thing.ThingName}"));
});

test("API routes all require the Cognito JWT authorizer", () => {
  for (const route of Object.values(t.findResources("AWS::ApiGatewayV2::Route"))) {
    assert.equal(route.Properties.AuthorizationType, "JWT");
  }
});

test("DynamoDB has point-in-time recovery", () => {
  t.hasResourceProperties("AWS::DynamoDB::GlobalTable", { Replicas: [Match.objectLike({ PointInTimeRecoverySpecification: { PointInTimeRecoveryEnabled: true } })] });
});

function personalWith(extra: Record<string, unknown>) {
  const c = { ...ctx, ...extra };
  return new VdvcStack(new App({ context: c }), "CanUiStack", {
    env: { region: "ap-south-1" },
    ccuThingName: c.ccuThingName,
    bedrockModelId: "",
    interpreter: c.interpreter,
    languageCode: c.languageCode,
    instanceType: c.instanceType,
    allowLocalhostCors: false,
    enableIotLogging: false,
    retainData: false,
    cognitoPlus: false,
    mfaRequired: true,
    natGateway: c.natGateway as boolean,
    canUiAllowedCidr: c.canUiAllowedCidr as string,
  });
}

test("direct CAN UI: port 8080 open to the given /32 only, password mode, URL output", () => {
  const tpl = Template.fromStack(personalWith({ canUiAllowedCidr: "203.0.113.7/32" }));
  const ingress = Object.values(tpl.findResources("AWS::EC2::SecurityGroup")).flatMap((sg) => sg.Properties.SecurityGroupIngress ?? []);
  assert.deepEqual(ingress.map((r: { CidrIp: string; FromPort: number; ToPort: number }) => [r.CidrIp, r.FromPort, r.ToPort]), [["203.0.113.7/32", 8080, 8080]]);
  assert.ok(JSON.stringify(tpl.toJSON()).includes("--can-ui-public"));
  tpl.hasOutput("CanUiUrl", {});
});

test("direct CAN UI: rejects open-to-the-world and NAT mode", () => {
  assert.throws(() => personalWith({ canUiAllowedCidr: "0.0.0.0/0" }), /between \/24 and \/32/);
  assert.throws(() => personalWith({ canUiAllowedCidr: "999.1.1.1/32" }), /IPv4 CIDR/);
  assert.throws(() => personalWith({ canUiAllowedCidr: "203.0.113.7/32", natGateway: true }), /natGateway=false/);
});

test("security group rule descriptions only use characters EC2 accepts", () => {
  // EC2: < 256 chars from a-zA-Z0-9. _-:/()#,@[]+=&;{}!$*
  const allowed = /^[a-zA-Z0-9. _\-:/()#,@\[\]+=&;{}!$*]{0,255}$/;
  for (const tpl of [Template.fromStack(personalWith({ canUiAllowedCidr: "203.0.113.7/32" })), t]) {
    for (const sg of Object.values(tpl.findResources("AWS::EC2::SecurityGroup"))) {
      for (const rule of [...(sg.Properties.SecurityGroupIngress ?? []), ...(sg.Properties.SecurityGroupEgress ?? [])]) {
        if (rule.Description !== undefined) assert.match(rule.Description, allowed, `invalid rule description: ${rule.Description}`);
      }
      assert.match(sg.Properties.GroupDescription, /^[a-zA-Z0-9. _\-:/()#,@\[\]+=&;{}!$*]{0,255}$/);
    }
  }
});
