import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Card } from "@/components/Card";
import { useConfig } from "@/hooks/queries";
import { hostedUiUrl, parseHashTokens, setTokens } from "@/lib/auth";

export function SignInView() {
  const cfg = useConfig();
  const nav = useNavigate();
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (window.location.hash.includes("access_token")) {
      const { access, id } = parseHashTokens(window.location.hash);
      if (access && id) {
        setTokens(access, id);
        nav("/", { replace: true });
      } else {
        setError("invalid auth callback");
      }
    }
  }, [nav]);

  return (
    <div className="min-h-screen flex items-center justify-center">
      <div className="w-96">
        <Card title="OptionsR Cockpit · Sign In">
          {error && <div className="text-crit text-sm mb-3">{error}</div>}
          {cfg.data?.cognito_app_client_id ? (
            <a
              href={hostedUiUrl(cfg.data)}
              className="block text-center bg-accent text-ink rounded py-2 font-semibold"
            >
              Sign in with Cognito
            </a>
          ) : (
            <div className="text-slate-400 text-sm">auth not configured</div>
          )}
          <div className="text-xs text-slate-500 mt-4">MFA required · Charles only</div>
        </Card>
      </div>
    </div>
  );
}
