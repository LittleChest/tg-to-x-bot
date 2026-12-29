import type { TgMessage, TgMessageEntity } from "./telegram";

export type SupportedMediaKind = "photo" | "video" | "animation";

export interface SupportedMediaItem {
  kind: SupportedMediaKind;
  fileId: string;
  fileUniqueId: string;
  mimeType: string;
  fileSize?: number;
  fileName?: string;
  sourceChannelMessageId: number;
  hasMediaSpoiler?: boolean;
}

export type WarningCode =
  | "MENTION_ESCAPED"
  | "TEXT_LINK_EXPANDED"
  | "BLOCKQUOTE_FORMATTED"
  | "SPOILER_TEXT"
  | "MEDIA_SPOILER"
  | "CODE_BLOCK"
  | "UNSUPPORTED_ATTACHMENT_IGNORED"
  | "OVERSIZED_MEDIA_SKIPPED"
  | "PHOTO_DOWNSCALED"
  | "THREAD_SPLIT";

export interface WarningItem {
  code: WarningCode;
  message: string;
}

export interface MediaBatch {
  kind: "photos" | "video" | "animation";
  items: SupportedMediaItem[];
}

export interface TweetSegment {
  text: string;
  mediaBatch?: MediaBatch;
}

export interface ThreadPlan {
  segments: TweetSegment[];
  warnings: WarningItem[];
}

export interface EvaluatedPostGroup {
  skip: boolean;
  skipReason?: string;
  captionMessageId: number;
  rawText: string;
  rawEntities: TgMessageEntity[];
  transformedText: string;
  media: SupportedMediaItem[];
  plan: ThreadPlan;
  warnings: WarningItem[];
  replyToChannelMessageId?: number;
}

export type PostGroupStatus =
  | "collecting"
  | "skipped"
  | "pending_confirm"
  | "forwarding"
  | "forwarded"
  | "resyncing";

export interface StoredXAuth {
  accessToken: string;
  refreshToken: string;
  expiresAt: number;
  username: string;
  userId: string;
  scope?: string;
}

export interface PendingOAuthState {
  state: string;
  codeVerifier: string;
  createdAt: number;
}

export interface PostGroupRow {
  group_key: string;
  primary_channel_msg_id: number;
  caption_channel_msg_id: number | null;
  primary_discussion_msg_id: number | null;
  reply_to_channel_msg_id: number | null;
  status: PostGroupStatus;
  button_msg_id: number | null;
  resync_button_msg_id: number | null;
  x_post_ids_json: string | null;
  x_url: string | null;
  forwarded_content_hash: string | null;
  ready_at: number | null;
  created_at: number;
  updated_at: number;
}

export interface ChannelItemRow {
  channel_msg_id: number;
  group_key: string;
  discussion_msg_id: number | null;
  is_skipped: number;
  skip_reason: string | null;
  message_json: string;
  updated_at: number;
}

export interface ParsedChannelItem {
  channelMsgId: number;
  groupKey: string;
  discussionMsgId: number | null;
  isSkipped: boolean;
  skipReason: string | null;
  message: TgMessage;
}
