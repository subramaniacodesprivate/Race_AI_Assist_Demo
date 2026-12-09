import { cognitoUserPoolsTokenProvider } from "aws-amplify/auth/cognito";
import { getConfig } from "./config";

export type Levels = Record<string, number>;

export interface ToolCall {
  name: string;
  input: Record<string, unknown>;
}

export interface VoiceCommandResponse {
  transcript: string;
  interpreter: string;
  llm_ms: number;
  toolCall: ToolCall;
  currentLevels: Levels;
  action: string;
  reply: string;
  status: "sent" | "awaiting_confirmation" | "answered" | "nothing_to_confirm" | "nothing_to_cancel";
  cmdId?: string;
  targetCmdId?: string;
  mqtt?: { topic: string; qos: number; payload: Record<string, unknown> };
}

export interface Ack {
  status: "received" | "applied" | "rejected" | "expired" | "duplicate" | "timeout" | "cancelled";
  reason?: string;
  seq: number;
  applied_levels?: Levels;
  can?: {
    request_id: string;
    request_name: string;
    request_data: string;
    status_id: string;
    status_name: string;
    status_data: string;
    changed_signals: Record<string, [number, number]>;
  };
  latency_ms?: { cloud_to_ccu?: number; can_round_trip?: number };
  ts_ms: number;
}

export interface CommandResponse {
  cmdId: string;
  ccuId: string;
  createdMs: number;
  ack: Ack | null;
}

export interface VehicleState {
  ccuId: string;
  online: boolean;
  levels: Levels;
  functions: { id: string; name: string }[];
  state: { esp_state?: string; vehicle_speed_kph?: number; can_ok?: boolean; received_ms?: number } | null;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  // User-pool tokens only (refreshed automatically). Independent of the identity pool,
  // which is used just for the Transcribe stream.
  const tokens = await cognitoUserPoolsTokenProvider.getTokens();
  const token = tokens?.idToken?.toString();
  if (!token) throw new Error("not signed in");
  const res = await fetch(getConfig().apiUrl.replace(/\/$/, "") + path, {
    method,
    headers: { Authorization: `Bearer ${token}`, ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { error?: string }).error ?? `HTTP ${res.status}`);
  return data as T;
}

export const api = {
  voiceCommand: (transcript: string) => request<VoiceCommandResponse>("POST", "/v1/voice-commands", { ccuId: getConfig().ccuId, transcript }),
  command: (cmdId: string) => request<CommandResponse>("GET", `/v1/commands/${encodeURIComponent(cmdId)}`),
  cancel: (cmdId: string) => request<VoiceCommandResponse>("POST", `/v1/commands/${encodeURIComponent(cmdId)}/cancel`),
  state: () => request<VehicleState>("GET", `/v1/vehicles/${encodeURIComponent(getConfig().ccuId)}/state`),
};
