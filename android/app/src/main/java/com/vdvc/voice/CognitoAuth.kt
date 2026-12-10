package com.vdvc.voice

import org.json.JSONObject

/**
 * Sign-in against the Cognito user pool (USER_PASSWORD_AUTH over TLS, TOTP MFA) and exchange of
 * the ID token for temporary AWS credentials (identity pool). Those credentials can only join the
 * voice signaling channel as a KVS viewer (IAM role AppViewerRole).
 */
class CognitoAuth(private val cfg: AppConfig, private val store: TokenStore) {
    private val idpUrl = "https://cognito-idp.${cfg.region}.amazonaws.com/"
    private val identityUrl = "https://cognito-identity.${cfg.region}.amazonaws.com/"
    private val provider = "cognito-idp.${cfg.region}.amazonaws.com/${cfg.userPoolId}"

    /** What the UI must ask next. */
    sealed class Step {
        object Done : Step()
        data class Mfa(val session: String, val username: String) : Step()
        data class NewPassword(val session: String, val username: String) : Step()
        data class MfaSetup(val session: String, val username: String, val secret: String) : Step()
    }

    @Volatile private var idToken: String? = null
    @Volatile private var idTokenExp: Long = 0
    @Volatile private var creds: AwsCredentials? = null
    @Volatile private var identityId: String? = null

    val signedIn: Boolean get() = store.refreshToken() != null

    suspend fun signIn(username: String, password: String): Step {
        val r = Http.awsJson(
            idpUrl, "AWSCognitoIdentityProviderService.InitiateAuth",
            JSONObject().put("AuthFlow", "USER_PASSWORD_AUTH").put("ClientId", cfg.clientId)
                .put("AuthParameters", JSONObject().put("USERNAME", username).put("PASSWORD", password)),
        )
        return handle(r, username)
    }

    suspend fun answerMfa(step: Step.Mfa, code: String): Step = respond("SOFTWARE_TOKEN_MFA", step.session, step.username, mapOf("SOFTWARE_TOKEN_MFA_CODE" to code.trim()))

    suspend fun answerNewPassword(step: Step.NewPassword, newPassword: String): Step = respond("NEW_PASSWORD_REQUIRED", step.session, step.username, mapOf("NEW_PASSWORD" to newPassword))

    suspend fun answerMfaSetup(step: Step.MfaSetup, code: String): Step {
        val v = Http.awsJson(
            idpUrl, "AWSCognitoIdentityProviderService.VerifySoftwareToken",
            JSONObject().put("Session", step.session).put("UserCode", code.trim()).put("FriendlyDeviceName", "VDVC Voice"),
        )
        if (v.optString("Status") != "SUCCESS") throw AwsError("EnableSoftwareTokenMFAException", "The code was not accepted")
        return respond("MFA_SETUP", v.optString("Session", step.session), step.username, emptyMap())
    }

    private suspend fun respond(challenge: String, session: String, username: String, answers: Map<String, String>): Step {
        val resp = JSONObject().put("USERNAME", username)
        answers.forEach { (k, v) -> resp.put(k, v) }
        val r = Http.awsJson(
            idpUrl, "AWSCognitoIdentityProviderService.RespondToAuthChallenge",
            JSONObject().put("ChallengeName", challenge).put("ClientId", cfg.clientId).put("Session", session).put("ChallengeResponses", resp),
        )
        return handle(r, username)
    }

    private suspend fun handle(r: JSONObject, username: String): Step {
        r.optJSONObject("AuthenticationResult")?.let { ar ->
            idToken = ar.getString("IdToken")
            idTokenExp = System.currentTimeMillis() / 1000 + ar.optLong("ExpiresIn", 3600)
            ar.optString("RefreshToken").takeIf { it.isNotEmpty() }?.let { store.save(username, it) }
            creds = null
            return Step.Done
        }
        val session = r.optString("Session")
        val params = r.optJSONObject("ChallengeParameters") ?: JSONObject()
        val user = params.optString("USER_ID_FOR_SRP").ifEmpty { username }
        return when (val name = r.optString("ChallengeName")) {
            "SOFTWARE_TOKEN_MFA" -> Step.Mfa(session, user)
            "NEW_PASSWORD_REQUIRED" -> Step.NewPassword(session, user)
            "MFA_SETUP" -> {
                val a = Http.awsJson(idpUrl, "AWSCognitoIdentityProviderService.AssociateSoftwareToken", JSONObject().put("Session", session))
                Step.MfaSetup(a.optString("Session", session), user, a.getString("SecretCode"))
            }
            else -> throw AwsError("UnsupportedChallenge", "Unsupported sign-in step: $name")
        }
    }

    private suspend fun freshIdToken(): String {
        val now = System.currentTimeMillis() / 1000
        idToken?.let { if (idTokenExp - now > 300) return it }
        val rt = store.refreshToken() ?: throw AwsError("NotSignedIn", "Please sign in")
        val r = Http.awsJson(
            idpUrl, "AWSCognitoIdentityProviderService.InitiateAuth",
            JSONObject().put("AuthFlow", "REFRESH_TOKEN_AUTH").put("ClientId", cfg.clientId)
                .put("AuthParameters", JSONObject().put("REFRESH_TOKEN", rt)),
        )
        val ar = r.getJSONObject("AuthenticationResult")
        idToken = ar.getString("IdToken")
        idTokenExp = now + ar.optLong("ExpiresIn", 3600)
        return idToken!!
    }

    /** Temporary AWS credentials (≤ 1 h) for the KVS viewer role. Cached until 5 min before expiry. */
    suspend fun awsCredentials(): AwsCredentials {
        val now = System.currentTimeMillis() / 1000
        creds?.let { if (it.expirationEpochS - now > 300) return it }
        val token = freshIdToken()
        val logins = JSONObject().put(provider, token)
        val id = identityId ?: Http.awsJson(
            identityUrl, "AWSCognitoIdentityService.GetId",
            JSONObject().put("IdentityPoolId", cfg.identityPoolId).put("Logins", logins),
        ).getString("IdentityId").also { identityId = it }
        val c = Http.awsJson(
            identityUrl, "AWSCognitoIdentityService.GetCredentialsForIdentity",
            JSONObject().put("IdentityId", id).put("Logins", logins),
        ).getJSONObject("Credentials")
        val exp = c.optDouble("Expiration", (now + 3600).toDouble()).toLong()
        return AwsCredentials(c.getString("AccessKeyId"), c.getString("SecretKey"), c.getString("SessionToken"), exp).also { creds = it }
    }

    fun signOut() {
        store.clear()
        idToken = null
        creds = null
        identityId = null
    }
}
