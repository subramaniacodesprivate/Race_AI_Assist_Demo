import * as fs from "node:fs";
import * as path from "node:path";
import { Aws, CfnOutput, Duration, Fn, RemovalPolicy, Stack, Validations, type StackProps } from "aws-cdk-lib";
import * as cognito from "aws-cdk-lib/aws-cognito";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kvs from "aws-cdk-lib/aws-kinesisvideo";
import * as logs from "aws-cdk-lib/aws-logs";
import * as s3assets from "aws-cdk-lib/aws-s3-assets";
import type { Construct } from "constructs";

export interface VdvcStackProps extends StackProps {
  /** CCU id = KVS viewer client id of the v2c-pipeline on the vehicle channel. */
  ccuId: string;
  /** Region where Nova 2 Sonic runs (in-region only: us-east-1, us-west-2, eu-north-1, ap-northeast-1). */
  bedrockRegion: string;
  sonicModelId: string;
  sonicVoiceId: string;
  /** Claude Sonnet inference profile for consult_reasoner, e.g. global.anthropic.claude-sonnet-4-6. */
  reasonerModelId: string;
  /** Used when the reasoner model is not enabled yet (e.g. apac.amazon.nova-lite-v1:0). "" = derived. */
  reasonerFallbackModelId?: string;
  /** CCU simulator instance type. */
  instanceType: string;
  gatewayInstanceType: string;
  /**
   * Availability zone for both instances: a letter ("a" | "b") or a full name ("ap-south-1b").
   * Use another zone when EC2 reports "insufficient capacity" for the instance type.
   */
  instanceAz?: string;
  retainData: boolean;
  /** Cognito Plus tier with threat protection in enforcement mode (small per-user cost). */
  cognitoPlus: boolean;
  /** Require TOTP MFA for every app user. */
  mfaRequired: boolean;
  /**
   * true: instances in private subnets behind a NAT gateway (no public IP).
   * false: no NAT gateway; instances in a public subnet with a public IP but NO inbound rules
   * and no SSH (Session Manager only). Saves the NAT gateway cost in personal accounts.
   */
  natGateway: boolean;
  /**
   * "" (default): CAN UI only via SSM port forwarding.
   * "<ip>/32": CAN UI reachable at http://<CCU public DNS>:8080 from this CIDR only, with HTTP basic auth.
   */
  canUiAllowedCidr?: string;
}

const REPO = path.resolve(__dirname, "..", "..");

/** Records why a cdk-nag finding is accepted for this demo. Shows up in the synth report. */
function ack(scope: Construct, id: string, reason: string) {
  Validations.of(scope).acknowledge({ id, reason });
}

/** "global.anthropic.claude-sonnet-4-6" -> "anthropic.claude-sonnet-4-6" */
export function baseModelId(profileOrModel: string): string {
  return profileOrModel.replace(/^(global|us|eu|apac|jp|au|ca|us-gov)\./, "");
}

export function fallbackProfile(bedrockRegion: string): string {
  const geo = bedrockRegion.startsWith("ap-") ? "apac" : bedrockRegion.startsWith("eu-") ? "eu" : "us";
  return `${geo}.amazon.nova-lite-v1:0`;
}

const SAFE_ID = /^[A-Za-z0-9._:-]{1,128}$/;

export class VdvcStack extends Stack {
  constructor(scope: Construct, id: string, props: VdvcStackProps) {
    super(scope, id, props);
    const removal = props.retainData ? RemovalPolicy.RETAIN : RemovalPolicy.DESTROY;
    const ccuId = props.ccuId;
    for (const [k, v] of Object.entries({ ccuId, sonicModelId: props.sonicModelId, sonicVoiceId: props.sonicVoiceId, reasonerModelId: props.reasonerModelId, bedrockRegion: props.bedrockRegion })) {
      if (!SAFE_ID.test(v)) throw new Error(`${k} has unexpected characters: "${v}"`);
    }
    const fallbackModel = (props.reasonerFallbackModelId ?? "").trim() || fallbackProfile(props.bedrockRegion);
    if (!SAFE_ID.test(fallbackModel)) throw new Error(`reasonerFallbackModelId has unexpected characters: "${fallbackModel}"`);

    // ------------------------------------------------------------------ KVS WebRTC signaling
    // Two channels so IAM can keep the phone and the vehicle apart (see specs/webrtc/README.md).
    const voiceChannel = new kvs.CfnSignalingChannel(this, "VoiceChannel", { name: `vdvc-voice-${Aws.STACK_NAME}`, type: "SINGLE_MASTER", messageTtlSeconds: 60 });
    const vehicleChannel = new kvs.CfnSignalingChannel(this, "VehicleChannel", { name: `vdvc-vehicle-${Aws.STACK_NAME}`, type: "SINGLE_MASTER", messageTtlSeconds: 60 });
    const signalingRead = ["kinesisvideo:GetSignalingChannelEndpoint", "kinesisvideo:GetIceServerConfig", "kinesisvideo:DescribeSignalingChannel"];

    // ------------------------------------------------------------------ auth (Android app)
    // Same user pool as v1 (same logical id and settings), so existing users and their TOTP stay.
    const userPool = new cognito.UserPool(this, "Users", {
      selfSignUpEnabled: false,
      signInAliases: { email: true },
      autoVerify: { email: true },
      passwordPolicy: { minLength: 12, requireDigits: true, requireLowercase: true, requireUppercase: true, requireSymbols: true, tempPasswordValidity: Duration.days(3) },
      mfa: props.mfaRequired ? cognito.Mfa.REQUIRED : cognito.Mfa.OPTIONAL,
      mfaSecondFactor: { otp: true, sms: false },
      accountRecovery: cognito.AccountRecovery.EMAIL_ONLY,
      featurePlan: props.cognitoPlus ? cognito.FeaturePlan.PLUS : cognito.FeaturePlan.ESSENTIALS,
      standardThreatProtectionMode: props.cognitoPlus ? cognito.StandardThreatProtectionMode.FULL_FUNCTION : undefined,
      deletionProtection: props.retainData,
      removalPolicy: removal,
    });
    if (!props.mfaRequired) ack(userPool, "AwsSolutions-COG2", "MFA disabled via context mfaRequired=false.");
    if (!props.cognitoPlus) {
      ack(userPool, "AwsSolutions-COG8", "Plus tier disabled via context cognitoPlus=false.");
      ack(userPool, "AwsSolutions-COG3", "Threat protection needs the Plus tier, disabled via context cognitoPlus=false.");
    }

    // Native app without a client secret. USER_PASSWORD_AUTH sends the password to Cognito over TLS
    // only (never to our own servers); TOTP is still required. The refresh token lets the driver
    // start a session in the car without typing a password.
    const appClient = userPool.addClient("AndroidClient", {
      authFlows: { userPassword: true },
      generateSecret: false,
      preventUserExistenceErrors: true,
      accessTokenValidity: Duration.hours(1),
      idTokenValidity: Duration.hours(1),
      refreshTokenValidity: Duration.days(30),
      enableTokenRevocation: true,
    });

    // Identity pool: signed-in app users get short-lived AWS credentials that can ONLY join the
    // voice signaling channel as a viewer.
    const identityPool = new cognito.CfnIdentityPool(this, "IdentityPool", {
      allowUnauthenticatedIdentities: false,
      cognitoIdentityProviders: [{ clientId: appClient.userPoolClientId, providerName: userPool.userPoolProviderName, serverSideTokenCheck: true }],
    });
    const appRole = new iam.Role(this, "AppViewerRole", {
      description: "Signed-in Android app users: KVS WebRTC viewer on the voice channel only",
      maxSessionDuration: Duration.hours(1),
      assumedBy: new iam.FederatedPrincipal(
        "cognito-identity.amazonaws.com",
        {
          StringEquals: { "cognito-identity.amazonaws.com:aud": identityPool.ref },
          "ForAnyValue:StringLike": { "cognito-identity.amazonaws.com:amr": "authenticated" },
        },
        "sts:AssumeRoleWithWebIdentity",
      ),
    });
    appRole.addToPolicy(new iam.PolicyStatement({ actions: ["kinesisvideo:ConnectAsViewer", ...signalingRead], resources: [voiceChannel.attrArn] }));
    new cognito.CfnIdentityPoolRoleAttachment(this, "IdentityPoolRoles", { identityPoolId: identityPool.ref, roles: { authenticated: appRole.roleArn } });

    // ------------------------------------------------------------------ network
    // Explicit AZs: no account lookup needed at synth time (works in CI without credentials).
    const vpc = new ec2.Vpc(this, "Vpc", {
      availabilityZones: [`${this.region}a`, `${this.region}b`],
      natGateways: props.natGateway ? 1 : 0,
      restrictDefaultSecurityGroup: true,
      subnetConfiguration: [
        { name: "public", subnetType: ec2.SubnetType.PUBLIC, cidrMask: 24, mapPublicIpOnLaunch: false },
        ...(props.natGateway ? [{ name: "private", subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS, cidrMask: 24 }] : []),
      ],
      flowLogs: {
        all: {
          destination: ec2.FlowLogDestination.toCloudWatchLogs(new logs.LogGroup(this, "VpcFlowLogs", { retention: logs.RetentionDays.ONE_MONTH, removalPolicy: RemovalPolicy.DESTROY })),
          trafficType: ec2.FlowLogTrafficType.ALL,
        },
      },
    });
    const subnetType = props.natGateway ? ec2.SubnetType.PRIVATE_WITH_EGRESS : ec2.SubnetType.PUBLIC;
    const azInput = (props.instanceAz ?? "").trim();
    const instanceAz = azInput === "" ? undefined : /^[a-z]$/.test(azInput) ? `${this.region}${azInput}` : azInput;
    if (instanceAz && ![`${this.region}a`, `${this.region}b`].includes(instanceAz)) {
      throw new Error(`instanceAz must be "a" or "b" (or ${this.region}a / ${this.region}b), got "${azInput}"`);
    }

    const canUiCidr = (props.canUiAllowedCidr ?? "").trim();
    if (canUiCidr) {
      const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\/(\d{1,2})$/.exec(canUiCidr);
      if (!m || m.slice(1, 5).some((o) => Number(o) > 255) || Number(m[5]) < 24 || Number(m[5]) > 32) {
        throw new Error(`canUiAllowedCidr must be an IPv4 CIDR between /24 and /32 (e.g. 203.0.113.7/32), got "${canUiCidr}"`);
      }
      if (props.natGateway) throw new Error("canUiAllowedCidr needs natGateway=false (the CCU has no public IP behind a NAT gateway); use make can-ui instead.");
    }

    // Both instances: NO inbound rules (except the optional CAN UI port), outbound only.
    // WebRTC: ICE/STUN/TURN to KVS on 443 and media to peers on high UDP ports. Security groups are
    // stateful, so the answers to these outbound flows come back without any inbound rule.
    const webrtcEgress = (sg: ec2.SecurityGroup) => {
      sg.addEgressRule(ec2.Peer.anyIpv4(), ec2.Port.tcp(443), "HTTPS: AWS APIs, KVS signaling WSS, TURN over TLS, package repos");
      sg.addEgressRule(ec2.Peer.anyIpv4(), ec2.Port.udp(443), "STUN and TURN (KVS)");
      sg.addEgressRule(ec2.Peer.anyIpv4(), ec2.Port.udpRange(1024, 65535), "WebRTC media and ICE checks to peers (outbound)");
    };
    const ccuSg = new ec2.SecurityGroup(this, "CcuSg", { vpc, allowAllOutbound: false, description: "VDVC CCU simulator: no inbound; outbound HTTPS + WebRTC only" });
    if (canUiCidr) ccuSg.addIngressRule(ec2.Peer.ipv4(canUiCidr), ec2.Port.tcp(8080), "CAN UI with basic auth, from the presenter IP only");
    webrtcEgress(ccuSg);
    const gwSg = new ec2.SecurityGroup(this, "GatewaySg", { vpc, allowAllOutbound: false, description: "VDVC cloud gateway: no inbound; outbound HTTPS + WebRTC only" });
    webrtcEgress(gwSg);

    const al2023 = ec2.MachineImage.fromSsmParameter("/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64", { os: ec2.OperatingSystemType.LINUX });
    const makeInstance = (name: string, instanceType: string, sg: ec2.SecurityGroup, role: iam.Role, userData: ec2.UserData, diskGb: number) => {
      const instance = new ec2.Instance(this, name, {
        vpc,
        vpcSubnets: instanceAz ? { subnetType, availabilityZones: [instanceAz] } : { subnetType },
        instanceType: new ec2.InstanceType(instanceType),
        // AL2023 arm64 with the newest supported kernel (fewer Inspector kernel findings than kernel-6.1)
        machineImage: al2023,
        securityGroup: sg,
        role,
        requireImdsv2: true,
        detailedMonitoring: true,
        // Without a NAT gateway the instance needs a public IP for outbound traffic only:
        // the security group still has no inbound rules and there is no SSH key.
        associatePublicIpAddress: !props.natGateway,
        userData,
        userDataCausesReplacement: true,
        blockDevices: [{ deviceName: "/dev/xvda", volume: ec2.BlockDeviceVolume.ebs(diskGb, { encrypted: true, volumeType: ec2.EbsDeviceVolumeType.GP3, deleteOnTermination: true }) }],
      });
      // IMDSv2 only, hop limit 1. The gateway container uses host networking, so it still reaches
      // the instance role while bridged containers cannot.
      (instance.node.defaultChild as ec2.CfnInstance).addPropertyOverride("MetadataOptions", { HttpTokens: "required", HttpEndpoint: "enabled", HttpPutResponseHopLimit: 1 });
      ack(instance, "AwsSolutions-EC29", "Demo instance is replaced on every code change (immutable deploy), so termination protection is intentionally off.");
      return instance;
    };
    const unpack = (asset: s3assets.Asset, dir: string) => [
      "set -euxo pipefail",
      `aws s3 cp s3://${asset.s3BucketName}/${asset.s3ObjectKey} /tmp/src.zip --region ${Aws.REGION}`,
      `rm -rf ${dir} && mkdir -p ${dir} && python3 -m zipfile -e /tmp/src.zip ${dir} && rm -f /tmp/src.zip`,
      `find ${dir} -name '*.sh' -exec chmod +x {} +`,
    ];

    // ------------------------------------------------------------------ cloud gateway (Graviton)
    for (const f of [["gateway", "specs", "llm", "tools.json"], ["gateway", "vdvc_gateway", "kvs_signaling.py"], ["ccu", "specs", "can", "vdvc.dbc"], ["ccu", "vdvc_ccu", "kvs_signaling.py"]]) {
      if (!fs.existsSync(path.join(REPO, ...f))) throw new Error(`${f.join("/")} is missing. Run scripts/sync-specs.sh first.`);
    }
    const gwAsset = new s3assets.Asset(this, "GatewayCode", {
      path: path.join(REPO, "gateway"),
      exclude: ["tests", "**/__pycache__", "*.pyc", ".pytest_cache", ".venv", "requirements-dev.txt"],
    });
    const gwRole = new iam.Role(this, "GatewayInstanceRole", { assumedBy: new iam.ServicePrincipal("ec2.amazonaws.com"), description: "VDVC cloud gateway: KVS master, Nova 2 Sonic, reasoner" });
    gwRole.addManagedPolicy(iam.ManagedPolicy.fromAwsManagedPolicyName("AmazonSSMManagedInstanceCore"));
    gwRole.addToPolicy(new iam.PolicyStatement({ actions: ["kinesisvideo:ConnectAsMaster", ...signalingRead], resources: [voiceChannel.attrArn, vehicleChannel.attrArn] }));
    const br = props.bedrockRegion;
    gwRole.addToPolicy(
      new iam.PolicyStatement({
        sid: "NovaSonic",
        actions: ["bedrock:InvokeModelWithBidirectionalStream", "bedrock:InvokeModel"],
        resources: [`arn:${Aws.PARTITION}:bedrock:${br}::foundation-model/${props.sonicModelId}`],
      }),
    );
    const reasonerResources = [props.reasonerModelId, fallbackModel].flatMap((m) => {
      const base = baseModelId(m);
      const arns = [`arn:${Aws.PARTITION}:bedrock:*::foundation-model/${base}*`];
      if (m !== base) arns.push(`arn:${Aws.PARTITION}:bedrock:${br}:${Aws.ACCOUNT_ID}:inference-profile/${m}`);
      if (m.startsWith("global.")) arns.push(`arn:${Aws.PARTITION}:bedrock:::foundation-model/${base}*`);
      return arns;
    });
    gwRole.addToPolicy(new iam.PolicyStatement({ sid: "Reasoner", actions: ["bedrock:InvokeModel"], resources: reasonerResources }));
    gwAsset.grantRead(gwRole);
    ack(gwRole, "AwsSolutions-IAM4", "AmazonSSMManagedInstanceCore is the AWS-maintained minimum for Session Manager (no SSH, no inbound ports).");
    ack(gwRole, "AwsSolutions-IAM5", "Cross-region and global inference profiles route to the same foundation model in several regions, so the model ARN region (and version suffix) is a wildcard; only InvokeModel on those model ids. Asset read is limited to this stack's CDK asset object.");

    const gwEnv = [
      `VDVC_VOICE_CHANNEL_ARN=${voiceChannel.attrArn}`,
      `VDVC_VEHICLE_CHANNEL_ARN=${vehicleChannel.attrArn}`,
      `VDVC_CCU_IDS=${ccuId}`,
      `AWS_REGION=${Aws.REGION}`,
      `AWS_DEFAULT_REGION=${Aws.REGION}`,
      `BEDROCK_REGION=${br}`,
      `SONIC_MODEL_ID=${props.sonicModelId}`,
      `SONIC_VOICE_ID=${props.sonicVoiceId}`,
      `REASONER_MODEL_ID=${props.reasonerModelId}`,
      `REASONER_FALLBACK_MODEL_ID=${fallbackModel}`,
      "LOG_LEVEL=INFO",
    ];
    const gwUserData = ec2.UserData.forLinux();
    gwUserData.addCommands(
      ...unpack(gwAsset, "/opt/vdvc-gateway/src"),
      "install -d -m 0755 /etc/vdvc",
      `printf '%s\\n' ${gwEnv.map((l) => `'${l}'`).join(" ")} > /etc/vdvc/gateway.env`,
      "cd /opt/vdvc-gateway/src && ./deploy/install.sh",
    );
    const gateway = makeInstance("GatewayInstance", props.gatewayInstanceType, gwSg, gwRole, gwUserData, 20);

    // ------------------------------------------------------------------ CCU simulator (Graviton)
    const ccuAsset = new s3assets.Asset(this, "CcuCode", {
      path: path.join(REPO, "ccu"),
      exclude: ["tests", "**/__pycache__", "*.pyc", ".pytest_cache", ".venv", "requirements-dev.txt"],
    });
    const ccuRole = new iam.Role(this, "CcuInstanceRole", { assumedBy: new iam.ServicePrincipal("ec2.amazonaws.com"), description: "VDVC CCU simulator instance" });
    ccuRole.addManagedPolicy(iam.ManagedPolicy.fromAwsManagedPolicyName("AmazonSSMManagedInstanceCore"));
    ccuRole.addToPolicy(new iam.PolicyStatement({ actions: ["kinesisvideo:ConnectAsViewer", ...signalingRead], resources: [vehicleChannel.attrArn] }));
    ccuAsset.grantRead(ccuRole);
    ack(ccuRole, "AwsSolutions-IAM4", "AmazonSSMManagedInstanceCore is the AWS-maintained minimum for Session Manager (no SSH, no inbound ports).");
    ack(ccuRole, "AwsSolutions-IAM5", "Read access is limited to this stack's CDK asset object.");

    const ccuUserData = ec2.UserData.forLinux();
    ccuUserData.addCommands(...unpack(ccuAsset, "/opt/vdvc/src"), `cd /opt/vdvc/src && ./scripts/install.sh ${ccuId} ${vehicleChannel.attrArn}${canUiCidr ? " --can-ui-public" : ""}`);
    const ccu = makeInstance("CcuInstance", props.instanceType, ccuSg, ccuRole, ccuUserData, 16);

    // CDK-managed helper functions (default SG restriction) are maintained by AWS CDK.
    for (const child of this.node.children) {
      if (child.node.id.startsWith("Custom::")) {
        ack(child, "AwsSolutions-L1", "CDK-managed custom resource handler; runtime is maintained by the aws-cdk-lib version.");
        ack(child, "AwsSolutions-IAM4", "CDK-managed custom resource handler uses AWSLambdaBasicExecutionRole for its own logs.");
        ack(child, "AwsSolutions-IAM5", "CDK-managed custom resource handler.");
      }
    }

    // ------------------------------------------------------------------ outputs
    const appConfig = Fn.join("", [
      '{"region":"', Aws.REGION,
      '","userPoolId":"', userPool.userPoolId,
      '","clientId":"', appClient.userPoolClientId,
      '","identityPoolId":"', identityPool.ref,
      '","voiceChannelArn":"', voiceChannel.attrArn,
      '"}',
    ]);
    new CfnOutput(this, "AppConfig", { value: appConfig, description: "Paste into the Android app (Settings -> Paste configuration). make app-config prints it." });
    new CfnOutput(this, "UserPoolId", { value: userPool.userPoolId });
    new CfnOutput(this, "AppClientId", { value: appClient.userPoolClientId });
    new CfnOutput(this, "IdentityPoolId", { value: identityPool.ref });
    new CfnOutput(this, "VoiceChannelArn", { value: voiceChannel.attrArn });
    new CfnOutput(this, "VehicleChannelArn", { value: vehicleChannel.attrArn });
    new CfnOutput(this, "BedrockRegion", { value: br });
    new CfnOutput(this, "GatewayInstanceId", { value: gateway.instanceId });
    new CfnOutput(this, "CcuId", { value: ccuId });
    new CfnOutput(this, "CcuInstanceId", { value: ccu.instanceId });
    if (canUiCidr) {
      new CfnOutput(this, "CanUiUrl", { value: `http://${ccu.instancePublicDnsName}:8080`, description: `Reachable from ${canUiCidr} only; user vdvc, password: make can-ui-password` });
    }
    new CfnOutput(this, "OpenCanUi", {
      value: `aws ssm start-session --region ${Aws.REGION} --target ${ccu.instanceId} --document-name AWS-StartPortForwardingSession --parameters portNumber=8080,localPortNumber=8080`,
    });
  }
}
