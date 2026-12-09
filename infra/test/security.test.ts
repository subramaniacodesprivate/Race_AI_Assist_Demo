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

test("personal profile: no NAT gateway, no account-wide IoT logging, no Bedrock permission", () => {
  assert.equal(Object.keys(personal.findResources("AWS::EC2::NatGateway")).length, 0);
  assert.equal(Object.keys(personal.findResources("AWS::EC2::EIP")).length, 0);
  assert.equal(Object.keys(personal.findResources("AWS::IoT::Logging")).length, 0);
  assert.ok(!JSON.stringify(personal.toJSON()).includes("bedrock:InvokeModel"));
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
