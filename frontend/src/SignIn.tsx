import { useState, type FormEvent } from "react";
import { confirmSignIn, signIn, type SignInOutput } from "aws-amplify/auth";
import QRCode from "qrcode";

type Step = "signin" | "newpw" | "totp" | "totp-setup";

/**
 * Cognito sign-in with the steps this user pool can ask for:
 * temporary password -> new password -> TOTP setup (QR) or TOTP code.
 * Users are created by an admin (scripts/create-demo-user.sh); self sign-up is disabled.
 */
export default function SignIn({ onSignedIn }: { onSignedIn: (name: string) => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [code, setCode] = useState("");
  const [step, setStep] = useState<Step>("signin");
  const [secret, setSecret] = useState("");
  const [qr, setQr] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function next(res: SignInOutput) {
    const s = res.nextStep;
    if (res.isSignedIn || s.signInStep === "DONE") return onSignedIn(email.trim());
    switch (s.signInStep) {
      case "CONFIRM_SIGN_IN_WITH_NEW_PASSWORD_REQUIRED":
        return setStep("newpw");
      case "CONTINUE_SIGN_IN_WITH_MFA_SETUP_SELECTION":
      case "CONTINUE_SIGN_IN_WITH_MFA_SELECTION":
        return next(await confirmSignIn({ challengeResponse: "TOTP" }));
      case "CONTINUE_SIGN_IN_WITH_TOTP_SETUP": {
        const uri = s.totpSetupDetails.getSetupUri("VDVC demo", email.trim());
        setSecret(s.totpSetupDetails.sharedSecret);
        setQr(await QRCode.toDataURL(uri.toString(), { margin: 1, width: 180 }));
        setCode("");
        return setStep("totp-setup");
      }
      case "CONFIRM_SIGN_IN_WITH_TOTP_CODE":
        setCode("");
        return setStep("totp");
      default:
        setError(`Unsupported sign-in step: ${s.signInStep}`);
    }
  }

  async function handle(e: FormEvent) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      if (step === "signin") await next(await signIn({ username: email.trim(), password }));
      else if (step === "newpw") await next(await confirmSignIn({ challengeResponse: newPassword }));
      else await next(await confirmSignIn({ challengeResponse: code.trim() }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="center">
      <form className="card signin" onSubmit={handle}>
        <h1>Vehicle Dynamics Voice Control</h1>
        <p className="muted">Cloud demo · sign in with your demo account</p>
        {step === "signin" && (
          <>
            <label>Email<input type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required /></label>
            <label>Password<input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
          </>
        )}
        {step === "newpw" && (
          <label>Choose a new password (min. 12 characters with upper, lower, digit and symbol)<input type="password" autoComplete="new-password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} required minLength={12} /></label>
        )}
        {step === "totp-setup" && (
          <>
            <p>Scan this code with an authenticator app (Microsoft/Google Authenticator, 1Password…), then enter the 6-digit code.</p>
            {qr && <img className="qr" src={qr} alt="TOTP QR code" width={180} height={180} />}
            <p className="muted small">Or enter this key manually: <span className="mono">{secret}</span></p>
            <label>6-digit code<input inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" value={code} onChange={(e) => setCode(e.target.value)} required /></label>
          </>
        )}
        {step === "totp" && <label>Authenticator code<input inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" value={code} onChange={(e) => setCode(e.target.value)} required /></label>}
        {error && <p className="error">{error}</p>}
        <button type="submit" disabled={busy}>{busy ? "…" : step === "signin" ? "Sign in" : "Continue"}</button>
      </form>
    </div>
  );
}
