#!/usr/bin/env node
import { App, Tags, Validations } from "aws-cdk-lib";
import { AwsSolutionsChecks } from "cdk-nag";
import { VdvcStack } from "../lib/vdvc-stack";

const app = new App();
const ctx = (key: string, fallback: string) => String(app.node.tryGetContext(key) ?? fallback);
const bool = (key: string, fallback: boolean) => ctx(key, String(fallback)).toLowerCase() === "true";

const account = process.env.CDK_DEFAULT_ACCOUNT;
const region = ctx("region", process.env.CDK_DEFAULT_REGION ?? "ap-south-1");
const prefix = ctx("stackPrefix", "Vdvc");

new VdvcStack(app, `${prefix}Stack`, {
  env: { account, region },
  description: "VDVC demo v2: Android app -> KVS WebRTC -> gateway (Nova 2 Sonic + Claude Sonnet) -> tool2can-MCP on the CCU (Graviton) -> CAN -> simulated ESP",
  ccuId: ctx("ccuId", ctx("ccuThingName", "ccu-sim-01")),
  bedrockRegion: ctx("bedrockRegion", "ap-northeast-1"),
  sonicModelId: ctx("sonicModelId", "amazon.nova-2-sonic-v1:0"),
  sonicVoiceId: ctx("sonicVoiceId", "matthew"),
  reasonerModelId: ctx("reasonerModelId", "global.anthropic.claude-sonnet-4-6"),
  reasonerFallbackModelId: ctx("reasonerFallbackModelId", ""),
  instanceType: ctx("instanceType", "t4g.small"),
  gatewayInstanceType: ctx("gatewayInstanceType", "t4g.small"),
  instanceAz: ctx("instanceAz", "b"),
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
