#!/usr/bin/env node
import { App, Tags, Validations } from "aws-cdk-lib";
import { AwsSolutionsChecks } from "cdk-nag";
import { VdvcStack } from "../lib/vdvc-stack";
import { VdvcWafStack } from "../lib/waf-stack";

const app = new App();
const ctx = (key: string, fallback: string) => String(app.node.tryGetContext(key) ?? fallback);
const bool = (key: string, fallback: boolean) => ctx(key, String(fallback)).toLowerCase() === "true";

const account = process.env.CDK_DEFAULT_ACCOUNT;
const region = ctx("region", process.env.CDK_DEFAULT_REGION ?? "ap-south-1");
const prefix = ctx("stackPrefix", "Vdvc");
const enableWaf = bool("enableWaf", true);

let webAclArn: string | undefined;
if (enableWaf) {
  const waf = new VdvcWafStack(app, `${prefix}Waf`, { env: { account, region: "us-east-1" }, crossRegionReferences: true, description: "VDVC demo: WAF web ACL for CloudFront (us-east-1)" });
  webAclArn = waf.webAclArn;
}

const interpreter = ctx("interpreter", "bedrock") === "rules" ? "rules" : "bedrock";
new VdvcStack(app, `${prefix}Stack`, {
  env: { account, region },
  crossRegionReferences: enableWaf,
  description: "VDVC demo: voice -> LLM -> MQTT -> CCU (Graviton) -> CAN -> simulated ESP",
  ccuThingName: ctx("ccuThingName", "ccu-sim-01"),
  bedrockModelId: ctx("bedrockModelId", ""),
  interpreter,
  languageCode: ctx("languageCode", "en-US"),
  instanceType: ctx("instanceType", "t4g.small"),
  webAclArn,
  allowLocalhostCors: bool("allowLocalhostCors", false),
  enableIotLogging: bool("enableIotLogging", true),
  retainData: bool("retainData", false),
  cognitoPlus: bool("cognitoPlus", true),
  mfaRequired: bool("mfaRequired", true),
  natGateway: bool("natGateway", true),
  canUiAllowedCidr: ctx("canUiAllowedCidr", ""),
});

Tags.of(app).add("project", "vdvc-demo");
Tags.of(app).add("managed-by", "cdk");

// Security checks at synth time. Unacknowledged findings fail `cdk synth`.
Validations.of(app).addPlugins(new AwsSolutionsChecks(app, { verbose: true }));
