import { useEffect, useState } from "react";
import { getCurrentUser, signOut } from "aws-amplify/auth";
import SignIn from "./SignIn";
import VoiceControl from "./VoiceControl";

export default function App() {
  const [user, setUser] = useState<string | null | undefined>(undefined);

  useEffect(() => {
    getCurrentUser()
      .then((u) => setUser(u.signInDetails?.loginId ?? u.username))
      .catch(() => setUser(null));
  }, []);

  if (user === undefined) return <div className="center muted">Loading…</div>;
  if (user === null) return <SignIn onSignedIn={(name) => setUser(name)} />;
  return (
    <VoiceControl
      user={user}
      onSignOut={async () => {
        await signOut();
        setUser(null);
      }}
    />
  );
}
