import type {
  XCreatePostRequest,
  XCreatePostResponse,
  XDeletePostResponse,
  XMediaCategory,
  XMediaUploadResponse,
  XOAuthTokenResponse,
  XUserMeResponse,
} from "../types/x";

export const X_API_BASE = "https://api.x.com";
export const X_OAUTH_AUTHORIZE_URL = "https://x.com/i/oauth2/authorize";
export const X_OAUTH_SCOPES = [
  "tweet.read",
  "tweet.write",
  "users.read",
  "media",
  "offline.access",
] as const;

const CHUNK_SIZE_BYTES = 4 * 1024 * 1024; // 4 MB chunks (v2 append accepts up to 8 MB multipart)
const MAX_MEDIA_STATUS_POLLS = 30;

export class XApiError extends Error {
  readonly status: number;
  readonly endpoint: string;
  readonly bodyText: string;

  constructor(endpoint: string, status: number, bodyText: string) {
    super(`X API ${endpoint} failed (${status}): ${bodyText}`);
    this.name = "XApiError";
    this.endpoint = endpoint;
    this.status = status;
    this.bodyText = bodyText;
  }
}

export function base64UrlEncode(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i++) {
    binary += String.fromCharCode(bytes[i]!);
  }
  return btoa(binary)
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/g, "");
}

export async function generatePkcePair(): Promise<{
  state: string;
  codeVerifier: string;
  codeChallenge: string;
}> {
  const stateBytes = new Uint8Array(24);
  crypto.getRandomValues(stateBytes);
  const verifierBytes = new Uint8Array(48);
  crypto.getRandomValues(verifierBytes);

  const state = base64UrlEncode(stateBytes);
  const codeVerifier = base64UrlEncode(verifierBytes);

  const digest = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(codeVerifier),
  );
  const codeChallenge = base64UrlEncode(new Uint8Array(digest));

  return { state, codeVerifier, codeChallenge };
}

export function buildXAuthorizeUrl(params: {
  clientId: string;
  redirectUri: string;
  state: string;
  codeChallenge: string;
}): string {
  const url = new URL(X_OAUTH_AUTHORIZE_URL);
  url.searchParams.set("response_type", "code");
  url.searchParams.set("client_id", params.clientId);
  url.searchParams.set("redirect_uri", params.redirectUri);
  url.searchParams.set("scope", X_OAUTH_SCOPES.join(" "));
  url.searchParams.set("state", params.state);
  url.searchParams.set("code_challenge", params.codeChallenge);
  url.searchParams.set("code_challenge_method", "S256");
  return url.toString();
}

function buildBasicAuthHeader(clientId: string, clientSecret: string): string {
  return `Basic ${btoa(`${clientId}:${clientSecret}`)}`;
}

function defaultSleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export class XClient {
  private readonly fetchImpl: typeof fetch;
  private readonly sleepImpl: (ms: number) => Promise<void>;

  constructor(
    fetchImpl: typeof fetch = (input, init) => fetch(input, init),
    sleepImpl: (ms: number) => Promise<void> = defaultSleep,
  ) {
    this.fetchImpl = fetchImpl;
    this.sleepImpl = sleepImpl;
  }

  async exchangeCodeForToken(params: {
    clientId: string;
    clientSecret: string;
    code: string;
    redirectUri: string;
    codeVerifier: string;
  }): Promise<XOAuthTokenResponse> {
    const endpoint = "/2/oauth2/token";
    const form = new URLSearchParams({
      grant_type: "authorization_code",
      code: params.code,
      redirect_uri: params.redirectUri,
      code_verifier: params.codeVerifier,
    });

    const res = await this.fetchImpl(`${X_API_BASE}${endpoint}`, {
      method: "POST",
      headers: {
        Authorization: buildBasicAuthHeader(params.clientId, params.clientSecret),
        "Content-Type": "application/x-www-form-urlencoded",
      },
      body: form.toString(),
    });

    if (!res.ok) {
      throw new XApiError(endpoint, res.status, await res.text());
    }
    return (await res.json()) as XOAuthTokenResponse;
  }

  async refreshAccessToken(params: {
    clientId: string;
    clientSecret: string;
    refreshToken: string;
  }): Promise<XOAuthTokenResponse> {
    const endpoint = "/2/oauth2/token";
    const form = new URLSearchParams({
      grant_type: "refresh_token",
      refresh_token: params.refreshToken,
    });

    const res = await this.fetchImpl(`${X_API_BASE}${endpoint}`, {
      method: "POST",
      headers: {
        Authorization: buildBasicAuthHeader(params.clientId, params.clientSecret),
        "Content-Type": "application/x-www-form-urlencoded",
      },
      body: form.toString(),
    });

    if (!res.ok) {
      throw new XApiError(endpoint, res.status, await res.text());
    }
    return (await res.json()) as XOAuthTokenResponse;
  }

  async getMe(accessToken: string): Promise<{ id: string; username: string; name: string }> {
    const endpoint = "/2/users/me";
    const res = await this.fetchImpl(`${X_API_BASE}${endpoint}`, {
      method: "GET",
      headers: {
        Authorization: `Bearer ${accessToken}`,
      },
    });

    if (!res.ok) {
      throw new XApiError(endpoint, res.status, await res.text());
    }

    const json = (await res.json()) as XUserMeResponse;
    if (!json.data?.id || !json.data?.username) {
      throw new XApiError(endpoint, 500, JSON.stringify(json));
    }
    return json.data;
  }

  /**
   * Single-request v2 image upload using multipart/form-data with raw binary Blob
   * (zero base64 CPU overhead on Cloudflare Workers).
   */
  async uploadImage(
    accessToken: string,
    bytes: Uint8Array,
    mimeType: string,
    fileName = "image.jpg",
  ): Promise<string> {
    const endpoint = "/2/media/upload";
    const form = new FormData();
    form.append("media_category", "tweet_image");
    form.append("media", new Blob([bytes], { type: mimeType }), fileName);

    const res = await this.fetchImpl(`${X_API_BASE}${endpoint}`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${accessToken}`,
      },
      body: form,
    });

    if (!res.ok) {
      throw new XApiError(endpoint, res.status, await res.text());
    }

    const json = (await res.json()) as XMediaUploadResponse;
    if (!json.data?.id) {
      throw new XApiError(endpoint, 500, JSON.stringify(json));
    }
    return json.data.id;
  }

  /**
   * X API v2 chunked media upload (used for videos & GIFs):
   * 1. POST /2/media/upload/initialize
   * 2. POST /2/media/upload/{id}/append (multipart raw Blob chunks)
   * 3. POST /2/media/upload/{id}/finalize
   * 4. GET  /2/media/upload?command=STATUS&media_id={id} (poll until succeeded)
   */
  async uploadChunkedMedia(
    accessToken: string,
    bytes: Uint8Array,
    mimeType: string,
    mediaCategory: XMediaCategory,
    fileName = "media.mp4",
  ): Promise<string> {
    // 1. INIT
    const initEndpoint = "/2/media/upload/initialize";
    const initRes = await this.fetchImpl(`${X_API_BASE}${initEndpoint}`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${accessToken}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        media_type: mimeType,
        total_bytes: bytes.byteLength,
        media_category: mediaCategory,
      }),
    });

    if (!initRes.ok) {
      throw new XApiError(initEndpoint, initRes.status, await initRes.text());
    }
    const initJson = (await initRes.json()) as XMediaUploadResponse;
    const mediaId = initJson.data?.id;
    if (!mediaId) {
      throw new XApiError(initEndpoint, 500, JSON.stringify(initJson));
    }

    // 2. APPEND chunks
    const appendEndpoint = `/2/media/upload/${encodeURIComponent(mediaId)}/append`;
    let segmentIndex = 0;
    for (let offset = 0; offset < bytes.byteLength; offset += CHUNK_SIZE_BYTES) {
      const end = Math.min(offset + CHUNK_SIZE_BYTES, bytes.byteLength);
      const chunk = bytes.subarray(offset, end);
      const form = new FormData();
      form.append("segment_index", String(segmentIndex));
      form.append("media", new Blob([chunk], { type: mimeType }), fileName);

      const appendRes = await this.fetchImpl(`${X_API_BASE}${appendEndpoint}`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${accessToken}`,
        },
        body: form,
      });

      if (!appendRes.ok) {
        throw new XApiError(
          appendEndpoint,
          appendRes.status,
          await appendRes.text(),
        );
      }
      segmentIndex++;
    }

    // 3. FINALIZE
    const finalizeEndpoint = `/2/media/upload/${encodeURIComponent(mediaId)}/finalize`;
    const finalizeRes = await this.fetchImpl(
      `${X_API_BASE}${finalizeEndpoint}`,
      {
        method: "POST",
        headers: {
          Authorization: `Bearer ${accessToken}`,
        },
      },
    );

    if (!finalizeRes.ok) {
      throw new XApiError(
        finalizeEndpoint,
        finalizeRes.status,
        await finalizeRes.text(),
      );
    }

    const finalizeJson = (await finalizeRes.json()) as XMediaUploadResponse;
    let processing = finalizeJson.data?.processing_info;

    // 4. STATUS polling if async transcoding is in progress
    let polls = 0;
    while (processing && processing.state !== "succeeded") {
      if (processing.state === "failed") {
        throw new XApiError(
          "/2/media/upload?command=STATUS",
          422,
          processing.error?.message ??
            processing.error?.name ??
            "X media processing failed",
        );
      }
      if (polls >= MAX_MEDIA_STATUS_POLLS) {
        throw new XApiError(
          "/2/media/upload?command=STATUS",
          504,
          "Timed out waiting for X media processing to complete",
        );
      }

      const waitSecs = Math.min(Math.max(processing.check_after_secs ?? 2, 1), 15);
      await this.sleepImpl(waitSecs * 1000);
      polls++;

      const statusEndpoint = `/2/media/upload?command=STATUS&media_id=${encodeURIComponent(mediaId)}`;
      const statusRes = await this.fetchImpl(`${X_API_BASE}${statusEndpoint}`, {
        method: "GET",
        headers: {
          Authorization: `Bearer ${accessToken}`,
        },
      });
      if (!statusRes.ok) {
        throw new XApiError(
          statusEndpoint,
          statusRes.status,
          await statusRes.text(),
        );
      }
      const statusJson = (await statusRes.json()) as XMediaUploadResponse;
      processing = statusJson.data?.processing_info;
    }

    return mediaId;
  }

  async createPost(
    accessToken: string,
    payload: XCreatePostRequest,
    idempotencyKey?: string,
  ): Promise<{ id: string; text: string }> {
    const endpoint = "/2/tweets";
    const headers: Record<string, string> = {
      Authorization: `Bearer ${accessToken}`,
      "Content-Type": "application/json",
    };
    if (idempotencyKey) {
      headers["Idempotency-Key"] = idempotencyKey;
    }

    const res = await this.fetchImpl(`${X_API_BASE}${endpoint}`, {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
    });

    if (!res.ok) {
      throw new XApiError(endpoint, res.status, await res.text());
    }

    const json = (await res.json()) as XCreatePostResponse;
    if (!json.data?.id) {
      throw new XApiError(endpoint, 500, JSON.stringify(json));
    }
    return { id: json.data.id, text: json.data.text };
  }

  async deletePost(
    accessToken: string,
    tweetId: string,
    ignoreNotFound = true,
  ): Promise<boolean> {
    const endpoint = `/2/tweets/${encodeURIComponent(tweetId)}`;
    const res = await this.fetchImpl(`${X_API_BASE}${endpoint}`, {
      method: "DELETE",
      headers: {
        Authorization: `Bearer ${accessToken}`,
      },
    });

    if (res.status === 404 && ignoreNotFound) {
      return false;
    }
    if (!res.ok) {
      throw new XApiError(endpoint, res.status, await res.text());
    }

    const json = (await res.json()) as XDeletePostResponse;
    return Boolean(json.data?.deleted);
  }
}
