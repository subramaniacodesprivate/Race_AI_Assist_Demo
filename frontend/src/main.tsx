import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Amplify } from "aws-amplify";
import { loadConfig } from "./config";
import App from "./App";
import "./styles.css";

const root = createRoot(document.getElementById("root")!);

loadConfig()
  .then((cfg) => {
    Amplify.configure({
      Auth: {
        Cognito: {
          userPoolId: cfg.userPoolId,
          userPoolClientId: cfg.userPoolClientId,
          identityPoolId: cfg.identityPoolId,
          loginWith: { email: true },
        },
      },
    });
    root.render(
      <StrictMode>
        <App />
      </StrictMode>,
    );
  })
  .catch((err: Error) => {
    root.render(<pre className="fatal">Cannot start: {err.message}</pre>);
  });
