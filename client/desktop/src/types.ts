// The bridge contract shared with the web client (window.baskrDesktop).

export interface ServerProfile {
  id: string;
  name: string;
  url: string;
  lastConnectedAt?: string;
}

export interface DesktopState {
  activeServerId: string | null;
  servers: ServerProfile[];
}

export interface BaskrDesktopApiRequest {
  serverUrl: string;
  path: string;
  method?: string;
  headers?: Record<string, string>;
  body?: string | null;
  bodyBase64?: string | null;
  /** Names the request for cancelRequest. Must be unique among requests in flight. */
  requestId?: string;
}

export interface BaskrDesktopApiResponse {
  status: number;
  statusText: string;
  headers: Record<string, string>;
  bodyBase64: string;
}

export interface BaskrDesktopBridge {
  readonly isDesktop: true;
  readonly platform: string;
  readonly appVersion: string;
  apiRequest(req: BaskrDesktopApiRequest): Promise<BaskrDesktopApiResponse>;
  cancelRequest(requestId: string): Promise<void>;
  getState(): Promise<DesktopState>;
  saveState(state: DesktopState): Promise<void>;
  /** Returns the token only if it was saved for this server ID and origin. */
  getToken(serverId: string, expectedOrigin: string): Promise<string | null>;
  setToken(serverId: string, token: string, serverOrigin: string): Promise<void>;
  clearToken(serverId: string): Promise<void>;
  getPendingConnectUri(): Promise<string | null>;
  onConnectUri(cb: (uri: string) => void): () => void;
  openExternal(url: string): Promise<void>;
}
