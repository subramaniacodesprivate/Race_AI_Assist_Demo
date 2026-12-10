"""Bridges boto3's credential chain (EC2 instance role via IMDSv2) to the smithy-based SDK used for
the Bedrock bidirectional stream."""

from __future__ import annotations

import asyncio

from smithy_aws_core.identity import AWSCredentialsIdentity


class Boto3CredentialsResolver:
    def __init__(self, session=None):
        import boto3

        self._session = session or boto3.Session()

    async def get_identity(self, *, properties=None) -> AWSCredentialsIdentity:
        def frozen():
            creds = self._session.get_credentials()
            if creds is None:
                raise RuntimeError("no AWS credentials for Bedrock")
            return creds.get_frozen_credentials()

        c = await asyncio.to_thread(frozen)
        return AWSCredentialsIdentity(access_key_id=c.access_key, secret_access_key=c.secret_key, session_token=c.token)
