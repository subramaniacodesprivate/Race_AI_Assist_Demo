export interface AppConfig {
  region: string;
  userPoolId: string;
  userPoolClientId: string;
  identityPoolId: string;
  apiUrl: string;
  ccuId: string;
  languageCode: string;
}

let config: AppConfig | null = null;

/** Runtime config written by the CDK deployment (config.json next to index.html). */
export async function loadConfig(): Promise<AppConfig> {
  const res = await fetch("/config.json", { cache: "no-store" });
  if (!res.ok) throw new Error(`config.json not found (${res.status})`);
  config = (await res.json()) as AppConfig;
  return config;
}

export function getConfig(): AppConfig {
  if (!config) throw new Error("config not loaded");
  return config;
}
