export interface XOAuthTokenResponse {
  token_type: string;
  expires_in: number;
  access_token: string;
  scope?: string;
  refresh_token?: string;
}

export interface XUserMeResponse {
  data?: {
    id: string;
    name: string;
    username: string;
  };
  errors?: XApiProblem[];
}

export interface XApiProblem {
  title?: string;
  detail?: string;
  type?: string;
  status?: number;
  message?: string;
}

export interface XCreatePostRequest {
  text?: string;
  media?: {
    media_ids: string[];
  };
  reply?: {
    in_reply_to_tweet_id: string;
  };
}

export interface XCreatePostResponse {
  data?: {
    id: string;
    text: string;
    edit_history_tweet_ids?: string[];
  };
  errors?: XApiProblem[];
}

export interface XDeletePostResponse {
  data?: {
    deleted: boolean;
  };
  errors?: XApiProblem[];
}

export type XMediaCategory = "tweet_image" | "tweet_video" | "tweet_gif";

export interface XProcessingInfo {
  state: "pending" | "in_progress" | "failed" | "succeeded";
  check_after_secs?: number;
  progress_percent?: number;
  error?: {
    code?: number;
    name?: string;
    message?: string;
  };
}

export interface XMediaUploadData {
  id: string;
  media_key?: string;
  size?: number;
  expires_after_secs?: number;
  processing_info?: XProcessingInfo;
}

export interface XMediaUploadResponse {
  data?: XMediaUploadData;
  errors?: XApiProblem[];
}
