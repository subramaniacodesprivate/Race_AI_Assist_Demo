import * as fs from "node:fs";
import * as path from "node:path";
import { Aws, CfnOutput, Duration, RemovalPolicy, Stack, Validations, type StackProps } from "aws-cdk-lib";
import * as apigw from "aws-cdk-lib/aws-apigateway";
import * as apigwv2 from "aws-cdk-lib/aws-apigatewayv2";
import { HttpUserPoolAuthorizer } from "aws-cdk-lib/aws-apigatewayv2-authorizers";
import { HttpLambdaIntegration } from "aws-cdk-lib/aws-apigatewayv2-integrations";
import * as cloudfront from "aws-cdk-lib/aws-cloudfront";
import * as origins from "aws-cdk-lib/aws-cloudfront-origins";
import * as cognito from "aws-cdk-lib/aws-cognito";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as iam from "aws-cdk-lib/aws-iam";
import * as iot from "aws-cdk-lib/aws-iot";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as s3assets from "aws-cdk-lib/aws-s3-assets";
import * as s3deploy from "aws-cdk-lib/aws-s3-deployment";
import type { Construct } from "constructs";

export interface VdvcStackProps extends StackProps {
  ccuThingName: string;
  bedrockModelId: string;
  interpreter: "bedrock" | "rules";
  languageCode: string;
  instanceType: string;
  webAclArn?: string;
  allowLocalhostCors: boolean;
  enableIotLogging: boolean;
  retainData: boolean;
  /** Cognito Plus tier with threat protection in enforcement mode (small per-user cost). */
  cognitoPlus: boolean;
  /** Require TOTP MFA for every web user. */
  mfaRequired: boolean;
  /**
   * true: CCU in a private subnet behind a NAT gateway (no public IP, hardened profile).
   * false: no NAT gateway; CCU in a public subnet with a public IP but still NO inbound rules
   * and no SSH (Session Manager only). Saves the NAT gateway cost in personal accounts.
   */
  natGateway: boolean;
  /**
   * "" (default): CAN UI only via SSM port forwarding.
   * "<ip>/32": CAN UI reachable at http://<instance public DNS>:8080 from this CIDR only,
   * with HTTP basic auth (password generated on the instance). Needs natGateway=false.
   */
  canUiAllowedCidr?: string;
}

const REPO = path.resolve(__dirname, "..", "..");

/** Records why a cdk-nag finding is accepted for this demo. Shows up in the synth report. */
function ack(scope: Construct, id: string, reason: string) {
  Validations.of(scope).acknowledge({ id, reason });
}

export class VdvcStack extends Stack {
  constructor(scope: Construct, id: string, props: VdvcStackProps) {
    super(scope, id, props);
    const removal = props.retainData ? RemovalPolicy.RETAIN : RemovalPolicy.DESTROY;
    const thing = props.ccuThingName;

    // ------------------------------------------------------------------ storage
    const logsBucket = new s3.Bucket(this, "AccessLogs", {
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      minimumTLSVersion: 1.2,
      objectOwnership: s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
      versioned: true,
      lifecycleRules: [{ expiration: Duration.days(90), noncurrentVersionExpiration: Duration.days(30) }],
      removalPolicy: removal,
      autoDeleteObjects: !props.retainData,
    });
    ack(logsBucket, "AwsSolutions-S1", "This bucket is the server access log destination; logging it to itself would loop.");

    const siteBucket = new s3.Bucket(this, "Site", {
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      minimumTLSVersion: 1.2,
      objectOwnership: s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
      versioned: true,
      serverAccessLogsBucket: logsBucket,
      serverAccessLogsPrefix: "site/",
      lifecycleRules: [{ noncurrentVersionExpiration: Duration.days(30) }],
      removalPolicy: RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
    });

    const table = new dynamodb.TableV2(this, "Table", {
      partitionKey: { name: "pk", type: dynamodb.AttributeType.STRING },
      billing: dynamodb.Billing.onDemand(),
      timeToLiveAttribute: "ttl",
      pointInTimeRecoverySpecification: { pointInTimeRecoveryEnabled: true },
      deletionProtection: props.retainData,
      removalPolicy: removal,
    });

    // ------------------------------------------------------------------ auth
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

    const userPoolClient = userPool.addClient("WebClient", {
      authFlows: { userSrp: true },
      generateSecret: false,
      preventUserExistenceErrors: true,
      accessTokenValidity: Duration.hours(1),
      idTokenValidity: Duration.hours(1),
      refreshTokenValidity: Duration.hours(12),
      enableTokenRevocation: true,
    });

    // Identity pool: gives signed-in users short-lived AWS credentials that can ONLY start a Transcribe stream.
    const identityPool = new cognito.CfnIdentityPool(this, "IdentityPool", {
      allowUnauthenticatedIdentities: false,
      cognitoIdentityProviders: [{ clientId: userPoolClient.userPoolClientId, providerName: userPool.userPoolProviderName, serverSideTokenCheck: true }],
    });
    const browserRole = new iam.Role(this, "BrowserTranscribeRole", {
      description: "Signed-in web users: Amazon Transcribe streaming only",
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
    browserRole.addToPolicy(new iam.PolicyStatement({ actions: ["transcribe:StartStreamTranscriptionWebSocket", "transcribe:StartStreamTranscription"], resources: ["*"] }));
    ack(browserRole, "AwsSolutions-IAM5", "Amazon Transcribe streaming actions do not support resource-level permissions; the role allows nothing else.");
    new cognito.CfnIdentityPoolRoleAttachment(this, "IdentityPoolRoles", { identityPoolId: identityPool.ref, roles: { authenticated: browserRole.roleArn } });

    // ------------------------------------------------------------------ CloudFront + site
    const apiOriginPattern = `https://*.execute-api.${Aws.REGION}.amazonaws.com`;
    const csp = [
      "default-src 'self'",
      "script-src 'self'",
      "style-src 'self'",
      "img-src 'self' data:",
      "font-src 'self'",
      "worker-src 'self'",
      `connect-src 'self' ${apiOriginPattern} https://cognito-idp.${Aws.REGION}.amazonaws.com https://cognito-identity.${Aws.REGION}.amazonaws.com wss://transcribestreaming.${Aws.REGION}.amazonaws.com:8443 https://transcribestreaming.${Aws.REGION}.amazonaws.com`,
      "object-src 'none'",
      "base-uri 'self'",
      "form-action 'self'",
      "frame-ancestors 'none'",
    ].join("; ");
    const headers = new cloudfront.ResponseHeadersPolicy(this, "SecurityHeaders", {
      securityHeadersBehavior: {
        contentSecurityPolicy: { contentSecurityPolicy: csp, override: true },
        strictTransportSecurity: { accessControlMaxAge: Duration.days(365), includeSubdomains: true, preload: false, override: true },
        contentTypeOptions: { override: true },
        frameOptions: { frameOption: cloudfront.HeadersFrameOption.DENY, override: true },
        referrerPolicy: { referrerPolicy: cloudfront.HeadersReferrerPolicy.STRICT_ORIGIN_WHEN_CROSS_ORIGIN, override: true },
      },
      customHeadersBehavior: { customHeaders: [{ header: "Permissions-Policy", value: "microphone=(self), camera=(), geolocation=()", override: true }] },
    });

    const distribution = new cloudfront.Distribution(this, "Web", {
      comment: "VDVC voice control demo",
      defaultRootObject: "index.html",
      httpVersion: cloudfront.HttpVersion.HTTP2_AND_3,
      priceClass: cloudfront.PriceClass.PRICE_CLASS_100,
      webAclId: props.webAclArn,
      defaultBehavior: {
        origin: origins.S3BucketOrigin.withOriginAccessControl(siteBucket),
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
        responseHeadersPolicy: headers,
        cachePolicy: cloudfront.CachePolicy.CACHING_OPTIMIZED,
      },
    });
    ack(distribution, "AwsSolutions-CFR1", "No geo restriction: the demo is presented from different countries.");
    ack(distribution, "AwsSolutions-CFR3", "CloudFront standard logs need ACL-enabled buckets (an S3 finding of its own); WAF metrics and S3 access logs cover the demo.");
    ack(distribution, "AwsSolutions-CFR4", "Uses the default *.cloudfront.net certificate. Add a custom domain + ACM certificate to enforce TLSv1.2_2021 at the viewer.");
    if (!props.webAclArn) ack(distribution, "AwsSolutions-CFR2", "WAF disabled via context enableWaf=false.");

    // ------------------------------------------------------------------ API Lambda
    const apiCode = path.join(REPO, "backend", "api");
    if (!fs.existsSync(path.join(apiCode, "specs", "functions.json"))) {
      throw new Error("backend/api/specs is missing. Run scripts/sync-specs.sh first.");
    }
    const apiLogs = new logs.LogGroup(this, "ApiFunctionLogs", { retention: logs.RetentionDays.ONE_MONTH, removalPolicy: RemovalPolicy.DESTROY });
    const apiFn = new lambda.Function(this, "ApiFunction", {
      description: "VDVC voice command API: LLM intent -> validated MQTT command",
      runtime: lambda.Runtime.PYTHON_3_13,
      architecture: lambda.Architecture.ARM_64,
      handler: "vdvc_api.handler.lambda_handler",
      code: lambda.Code.fromAsset(apiCode, { exclude: ["tests", "**/__pycache__", "*.pyc", ".pytest_cache", "requirements-dev.txt", "pyproject.toml"] }),
      memorySize: 512,
      timeout: Duration.seconds(20),
      tracing: lambda.Tracing.ACTIVE,
      logGroup: apiLogs,
      environment: {
        TABLE_NAME: table.tableName,
        ALLOWED_CCU_IDS: thing,
        INTERPRETER: props.interpreter,
        BEDROCK_MODEL_ID: props.bedrockModelId,
        COMMAND_TTL_MS: "10000",
        LOG_LEVEL: "INFO",
      },
    });
    table.grantReadWriteData(apiFn);
    apiFn.addToRolePolicy(new iam.PolicyStatement({ actions: ["iot:Publish"], resources: [`arn:${Aws.PARTITION}:iot:${Aws.REGION}:${Aws.ACCOUNT_ID}:topic/vdvc/v1/${thing}/cmd`] }));
    apiFn.addToRolePolicy(new iam.PolicyStatement({ actions: ["iot:DescribeEndpoint"], resources: ["*"] }));
    if (props.bedrockModelId) {
      apiFn.addToRolePolicy(
        new iam.PolicyStatement({
          actions: ["bedrock:InvokeModel"],
          resources: [`arn:${Aws.PARTITION}:bedrock:*::foundation-model/*`, `arn:${Aws.PARTITION}:bedrock:${Aws.REGION}:${Aws.ACCOUNT_ID}:inference-profile/${props.bedrockModelId}`],
        }),
      );
    }
    ack(apiFn, "AwsSolutions-L1", "Python 3.13 is a supported Lambda runtime (no Security Hub Lambda.2 finding). Move to the newest runtime after testing.");
    ack(apiFn, "AwsSolutions-IAM4", "AWSLambdaBasicExecutionRole is the minimal managed policy for writing the function's own logs.");
    ack(apiFn, "AwsSolutions-IAM5", "iot:DescribeEndpoint has no resource-level permissions. Cross-region inference profiles route to foundation models in several regions, so the model ARN region is a wildcard; access is limited to InvokeModel.");

    // ------------------------------------------------------------------ HTTP API
    const allowOrigins = [`https://${distribution.distributionDomainName}`];
    if (props.allowLocalhostCors) allowOrigins.push("http://localhost:5173");
    const httpApi = new apigwv2.HttpApi(this, "HttpApi", {
      description: "VDVC demo API",
      createDefaultStage: false,
      corsPreflight: {
        allowOrigins,
        allowHeaders: ["authorization", "content-type"],
        allowMethods: [apigwv2.CorsHttpMethod.GET, apigwv2.CorsHttpMethod.POST, apigwv2.CorsHttpMethod.OPTIONS],
        maxAge: Duration.hours(1),
      },
    });
    const accessLogs = new logs.LogGroup(this, "ApiAccessLogs", { retention: logs.RetentionDays.ONE_MONTH, removalPolicy: RemovalPolicy.DESTROY });
    new apigwv2.HttpStage(this, "DefaultStage", {
      httpApi,
      stageName: "$default",
      autoDeploy: true,
      throttle: { rateLimit: 10, burstLimit: 20 },
      accessLogSettings: {
        destination: new apigwv2.LogGroupLogDestination(accessLogs),
        format: apigw.AccessLogFormat.custom(
          JSON.stringify({
            requestId: "$context.requestId",
            ip: "$context.identity.sourceIp",
            requestTime: "$context.requestTime",
            routeKey: "$context.routeKey",
            status: "$context.status",
            protocol: "$context.protocol",
            responseLength: "$context.responseLength",
            integrationLatency: "$context.integrationLatency",
            sub: "$context.authorizer.claims.sub",
          }),
        ),
      },
    });
    const authorizer = new HttpUserPoolAuthorizer("Cognito", userPool, { userPoolClients: [userPoolClient] });
    const integration = new HttpLambdaIntegration("Api", apiFn);
    const routes: [string, apigwv2.HttpMethod][] = [
      ["/v1/voice-commands", apigwv2.HttpMethod.POST],
      ["/v1/commands/{cmdId}", apigwv2.HttpMethod.GET],
      ["/v1/commands/{cmdId}/cancel", apigwv2.HttpMethod.POST],
      ["/v1/vehicles/{ccuId}/state", apigwv2.HttpMethod.GET],
    ];
    for (const [routePath, method] of routes) httpApi.addRoutes({ path: routePath, methods: [method], integration, authorizer });
    const apiUrl = `https://${httpApi.apiId}.execute-api.${Aws.REGION}.${Aws.URL_SUFFIX}`;

    // ------------------------------------------------------------------ frontend deployment
    const dist = path.join(REPO, "frontend", "dist");
    if (!fs.existsSync(path.join(dist, "index.html"))) {
      throw new Error("frontend/dist is missing. Run `npm ci && npm run build` in frontend/ first.");
    }
    new s3deploy.BucketDeployment(this, "DeploySite", {
      destinationBucket: siteBucket,
      distribution,
      distributionPaths: ["/*"],
      sources: [
        s3deploy.Source.asset(dist, { exclude: ["config.json"] }),
        s3deploy.Source.jsonData("config.json", {
          region: Aws.REGION,
          userPoolId: userPool.userPoolId,
          userPoolClientId: userPoolClient.userPoolClientId,
          identityPoolId: identityPool.ref,
          apiUrl,
          ccuId: thing,
          languageCode: props.languageCode,
        }),
      ],
      memoryLimit: 512,
    });

    // ------------------------------------------------------------------ IoT Core
    new iot.CfnThing(this, "CcuThing", { thingName: thing });
    const policyVar = "${iot:Connection.Thing.ThingName}";
    const arnBase = `arn:${Aws.PARTITION}:iot:${Aws.REGION}:${Aws.ACCOUNT_ID}`;
    const ccuPolicy = new iot.CfnPolicy(this, "CcuPolicy", {
      policyName: `vdvc-ccu-policy-${Aws.REGION}`,
      policyDocument: {
        Version: "2012-10-17",
        Statement: [
          { Effect: "Allow", Action: "iot:Connect", Resource: `${arnBase}:client/${policyVar}`, Condition: { Bool: { "iot:Connection.Thing.IsAttached": "true" } } },
          { Effect: "Allow", Action: "iot:Subscribe", Resource: `${arnBase}:topicfilter/vdvc/v1/${policyVar}/cmd` },
          { Effect: "Allow", Action: "iot:Receive", Resource: `${arnBase}:topic/vdvc/v1/${policyVar}/cmd` },
          { Effect: "Allow", Action: "iot:Publish", Resource: [`${arnBase}:topic/vdvc/v1/${policyVar}/ack`, `${arnBase}:topic/vdvc/v1/${policyVar}/state`] },
        ],
      },
    });

    const ruleErrors = new logs.LogGroup(this, "IotRuleErrors", { retention: logs.RetentionDays.ONE_MONTH, removalPolicy: RemovalPolicy.DESTROY });
    const ruleRole = new iam.Role(this, "IotRuleRole", { assumedBy: new iam.ServicePrincipal("iot.amazonaws.com"), description: "IoT rules: write acks/state to DynamoDB, errors to CloudWatch Logs" });
    ruleRole.addToPolicy(new iam.PolicyStatement({ actions: ["dynamodb:PutItem"], resources: [table.tableArn] }));
    ruleRole.addToPolicy(new iam.PolicyStatement({ actions: ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"], resources: [ruleErrors.logGroupArn, `${ruleErrors.logGroupArn}:*`] }));
    ack(ruleRole, "AwsSolutions-IAM5", "Log stream names are created at runtime inside the single rule-error log group.");

    const makeRule = (name: string, sql: string) =>
      new iot.CfnTopicRule(this, name, {
        topicRulePayload: {
          awsIotSqlVersion: "2016-03-23",
          ruleDisabled: false,
          sql,
          actions: [{ dynamoDBv2: { roleArn: ruleRole.roleArn, putItem: { tableName: table.tableName } } }],
          errorAction: { cloudwatchLogs: { roleArn: ruleRole.roleArn, logGroupName: ruleErrors.logGroupName } },
        },
      });
    makeRule("AckRule", "SELECT *, concat('ACK#', cmd_id) AS pk, topic(3) AS ccu_id, timestamp() AS received_ms, floor(timestamp() / 1000) + 86400 AS ttl FROM 'vdvc/v1/+/ack'");
    makeRule("StateRule", "SELECT *, concat('STATE#', topic(3)) AS pk, topic(3) AS ccu_id, timestamp() AS received_ms, floor(timestamp() / 1000) + 86400 AS ttl FROM 'vdvc/v1/+/state'");

    if (props.enableIotLogging) {
      const iotLogRole = new iam.Role(this, "IotLoggingRole", { assumedBy: new iam.ServicePrincipal("iot.amazonaws.com"), description: "AWS IoT Core logging (Device Defender audit: logging enabled)" });
      iotLogRole.addToPolicy(
        new iam.PolicyStatement({
          actions: ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:PutMetricFilter", "logs:PutRetentionPolicy"],
          resources: [`arn:${Aws.PARTITION}:logs:${Aws.REGION}:${Aws.ACCOUNT_ID}:log-group:AWSIotLogsV2:*`],
        }),
      );
      ack(iotLogRole, "AwsSolutions-IAM5", "IoT creates log streams at runtime inside the AWSIotLogsV2 log group only.");
      new iot.CfnLogging(this, "IotLogging", { accountId: Aws.ACCOUNT_ID, roleArn: iotLogRole.roleArn, defaultLogLevel: "ERROR" });
    }

    // ------------------------------------------------------------------ network for the CCU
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

    const canUiCidr = (props.canUiAllowedCidr ?? "").trim();
    if (canUiCidr) {
      const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\/(\d{1,2})$/.exec(canUiCidr);
      if (!m || m.slice(1, 5).some((o) => Number(o) > 255) || Number(m[5]) < 24 || Number(m[5]) > 32) {
        throw new Error(`canUiAllowedCidr must be an IPv4 CIDR between /24 and /32 (e.g. 203.0.113.7/32), got "${canUiCidr}"`);
      }
      if (props.natGateway) throw new Error("canUiAllowedCidr needs natGateway=false (the CCU has no public IP behind a NAT gateway); use make can-ui instead.");
    }
    const ccuSg = new ec2.SecurityGroup(this, "CcuSg", {
      vpc,
      allowAllOutbound: false,
      description: "VDVC CCU simulator: no inbound; outbound HTTPS + MQTT/TLS only",
    });
    if (canUiCidr) ccuSg.addIngressRule(ec2.Peer.ipv4(canUiCidr), ec2.Port.tcp(8080), "CAN UI with basic auth, from the presenter IP only");
    ccuSg.addEgressRule(ec2.Peer.anyIpv4(), ec2.Port.tcp(443), "HTTPS: SSM, S3, package repos, AWS APIs");
    ccuSg.addEgressRule(ec2.Peer.anyIpv4(), ec2.Port.tcp(8883), "MQTT over TLS to AWS IoT Core");

    // ------------------------------------------------------------------ CCU instance (Graviton)
    if (!fs.existsSync(path.join(REPO, "ccu", "specs", "can", "vdvc.dbc"))) {
      throw new Error("ccu/specs is missing. Run scripts/sync-specs.sh first.");
    }
    const ccuAsset = new s3assets.Asset(this, "CcuCode", {
      path: path.join(REPO, "ccu"),
      exclude: ["tests", "**/__pycache__", "*.pyc", ".pytest_cache", ".venv", "requirements-dev.txt"],
    });
    const ccuRole = new iam.Role(this, "CcuInstanceRole", { assumedBy: new iam.ServicePrincipal("ec2.amazonaws.com"), description: "VDVC CCU simulator instance" });
    ccuRole.addManagedPolicy(iam.ManagedPolicy.fromAwsManagedPolicyName("AmazonSSMManagedInstanceCore"));
    ccuRole.addToPolicy(new iam.PolicyStatement({ actions: ["ssm:GetParameter"], resources: [`arn:${Aws.PARTITION}:ssm:${Aws.REGION}:${Aws.ACCOUNT_ID}:parameter/vdvc/${thing}/*`] }));
    ccuAsset.grantRead(ccuRole);
    ack(ccuRole, "AwsSolutions-IAM4", "AmazonSSMManagedInstanceCore is the AWS-maintained minimum for Session Manager (no SSH, no inbound ports).");
    ack(ccuRole, "AwsSolutions-IAM5", "Read access is limited to this stack's CDK asset object and the /vdvc/<thing>/* parameters.");

    const userData = ec2.UserData.forLinux();
    userData.addCommands(
      "set -euxo pipefail",
      "mkdir -p /opt/vdvc/src",
      `aws s3 cp s3://${ccuAsset.s3BucketName}/${ccuAsset.s3ObjectKey} /tmp/ccu.zip --region ${Aws.REGION}`,
      "rm -rf /opt/vdvc/src && mkdir -p /opt/vdvc/src && python3 -m zipfile -e /tmp/ccu.zip /opt/vdvc/src && rm -f /tmp/ccu.zip",
      "chmod +x /opt/vdvc/src/scripts/*.sh",
      `cd /opt/vdvc/src && ./scripts/install.sh ${thing}${canUiCidr ? " --can-ui-public" : ""}`,
    );

    const instance = new ec2.Instance(this, "CcuInstance", {
      vpc,
      vpcSubnets: { subnetType: props.natGateway ? ec2.SubnetType.PRIVATE_WITH_EGRESS : ec2.SubnetType.PUBLIC },
      instanceType: new ec2.InstanceType(props.instanceType),
      // AL2023 arm64 with the newest supported kernel (fewer Inspector kernel findings than kernel-6.1)
      machineImage: ec2.MachineImage.fromSsmParameter("/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64", { os: ec2.OperatingSystemType.LINUX }),
      securityGroup: ccuSg,
      role: ccuRole,
      requireImdsv2: true,
      detailedMonitoring: true,
      // Without a NAT gateway the instance needs a public IP for outbound traffic only:
      // the security group still has no inbound rules and there is no SSH key.
      associatePublicIpAddress: !props.natGateway,
      userData,
      userDataCausesReplacement: true,
      blockDevices: [{ deviceName: "/dev/xvda", volume: ec2.BlockDeviceVolume.ebs(16, { encrypted: true, volumeType: ec2.EbsDeviceVolumeType.GP3, deleteOnTermination: true }) }],
    });
    // IMDSv2 only, hop limit 1 (containers on the host cannot reach instance credentials).
    (instance.node.defaultChild as ec2.CfnInstance).addPropertyOverride("MetadataOptions", { HttpTokens: "required", HttpEndpoint: "enabled", HttpPutResponseHopLimit: 1 });
    ack(instance, "AwsSolutions-EC29", "Demo instance is replaced on every code change (immutable deploy), so termination protection is intentionally off.");

    // CDK-managed helper functions (S3 deployment, auto-delete, default SG restriction) are maintained by AWS CDK.
    for (const child of this.node.children) {
      if (child.node.id.startsWith("Custom::")) {
        ack(child, "AwsSolutions-L1", "CDK-managed custom resource handler; runtime is maintained by the aws-cdk-lib version.");
        ack(child, "AwsSolutions-IAM4", "CDK-managed custom resource handler uses AWSLambdaBasicExecutionRole for its own logs.");
        ack(child, "AwsSolutions-IAM5", "CDK-managed custom resource handler needs object-level access to the site bucket and the CDK asset bucket.");
      }
    }

    // ------------------------------------------------------------------ outputs
    new CfnOutput(this, "WebUrl", { value: `https://${distribution.distributionDomainName}` });
    new CfnOutput(this, "ApiUrl", { value: apiUrl });
    new CfnOutput(this, "UserPoolId", { value: userPool.userPoolId });
    new CfnOutput(this, "UserPoolClientId", { value: userPoolClient.userPoolClientId });
    new CfnOutput(this, "IdentityPoolId", { value: identityPool.ref });
    new CfnOutput(this, "TableName", { value: table.tableName });
    new CfnOutput(this, "CcuThingName", { value: thing });
    new CfnOutput(this, "CcuPolicyName", { value: ccuPolicy.ref });
    new CfnOutput(this, "CcuInstanceId", { value: instance.instanceId });
    if (canUiCidr) {
      new CfnOutput(this, "CanUiUrl", { value: `http://${instance.instancePublicDnsName}:8080`, description: `Reachable from ${canUiCidr} only; user vdvc, password: make can-ui-password` });
    }
    new CfnOutput(this, "OpenCanUi", {
      value: `aws ssm start-session --region ${Aws.REGION} --target ${instance.instanceId} --document-name AWS-StartPortForwardingSession --parameters portNumber=8080,localPortNumber=8080`,
    });
  }
}
