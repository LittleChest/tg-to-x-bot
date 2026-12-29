export interface TgUser {
  id: number;
  is_bot: boolean;
  first_name: string;
  last_name?: string;
  username?: string;
}

export interface TgChat {
  id: number;
  type: "private" | "group" | "supergroup" | "channel";
  title?: string;
  username?: string;
}

export type TgMessageEntityType =
  | "mention"
  | "hashtag"
  | "cashtag"
  | "bot_command"
  | "url"
  | "email"
  | "phone_number"
  | "bold"
  | "italic"
  | "underline"
  | "strikethrough"
  | "spoiler"
  | "blockquote"
  | "expandable_blockquote"
  | "code"
  | "pre"
  | "text_link"
  | "text_mention"
  | "custom_emoji"
  | "date_time"
  | "bank_card_number"
  | "ton_address";

export interface TgMessageEntity {
  type: TgMessageEntityType | string;
  offset: number;
  length: number;
  url?: string;
  user?: TgUser;
  language?: string;
  custom_emoji_id?: string;
  unix_time?: number;
  date_time_format?: string;
}

export interface TgLinkPreviewOptions {
  is_disabled?: boolean;
  url?: string;
  prefer_small_media?: boolean;
  prefer_large_media?: boolean;
  show_above_text?: boolean;
}

export interface TgMessageOriginChannel {
  type: "channel";
  date: number;
  chat: TgChat;
  message_id: number;
  author_signature?: string;
}

export interface TgMessageOriginOther {
  type: "user" | "hidden_user" | "chat";
  date: number;
  [key: string]: unknown;
}

export type TgMessageOrigin = TgMessageOriginChannel | TgMessageOriginOther;

export interface TgExternalReplyInfo {
  origin: TgMessageOrigin;
  chat?: TgChat;
  message_id?: number;
  [key: string]: unknown;
}

export interface TgPhotoSize {
  file_id: string;
  file_unique_id: string;
  width: number;
  height: number;
  file_size?: number;
}

export interface TgVideo {
  file_id: string;
  file_unique_id: string;
  width: number;
  height: number;
  duration: number;
  file_name?: string;
  mime_type?: string;
  file_size?: number;
}

export interface TgAnimation {
  file_id: string;
  file_unique_id: string;
  width: number;
  height: number;
  duration: number;
  file_name?: string;
  mime_type?: string;
  file_size?: number;
}

export interface TgDocument {
  file_id: string;
  file_unique_id: string;
  file_name?: string;
  mime_type?: string;
  file_size?: number;
}

export interface TgMessage {
  message_id: number;
  message_thread_id?: number;
  from?: TgUser;
  sender_chat?: TgChat;
  date: number;
  chat: TgChat;
  forward_origin?: TgMessageOrigin;
  is_automatic_forward?: true;
  reply_to_message?: TgMessage;
  external_reply?: TgExternalReplyInfo;
  quote?: { text: string; entities?: TgMessageEntity[] };
  edit_date?: number;
  has_protected_content?: true;
  is_paid_post?: true;
  media_group_id?: string;
  author_signature?: string;
  text?: string;
  entities?: TgMessageEntity[];
  link_preview_options?: TgLinkPreviewOptions;
  animation?: TgAnimation;
  audio?: Record<string, unknown>;
  document?: TgDocument;
  live_photo?: Record<string, unknown>;
  paid_media?: Record<string, unknown>;
  photo?: TgPhotoSize[];
  sticker?: Record<string, unknown>;
  story?: Record<string, unknown>;
  video?: TgVideo;
  video_note?: Record<string, unknown>;
  voice?: Record<string, unknown>;
  widget?: Record<string, unknown>;
  caption?: string;
  caption_entities?: TgMessageEntity[];
  show_caption_above_media?: true;
  has_media_spoiler?: true;
  checklist?: Record<string, unknown>;
  contact?: Record<string, unknown>;
  dice?: Record<string, unknown>;
  game?: Record<string, unknown>;
  poll?: Record<string, unknown>;
  venue?: Record<string, unknown>;
  location?: Record<string, unknown>;
  invoice?: Record<string, unknown>;
}

export interface TgCallbackQuery {
  id: string;
  from: TgUser;
  message?: TgMessage;
  inline_message_id?: string;
  chat_instance: string;
  data?: string;
}

export interface TgUpdate {
  update_id: number;
  message?: TgMessage;
  edited_message?: TgMessage;
  channel_post?: TgMessage;
  edited_channel_post?: TgMessage;
  callback_query?: TgCallbackQuery;
}

export interface TgInlineKeyboardButton {
  text: string;
  callback_data?: string;
  url?: string;
}

export interface TgInlineKeyboardMarkup {
  inline_keyboard: TgInlineKeyboardButton[][];
}

export interface TgReplyParameters {
  message_id: number;
  chat_id?: number | string;
  allow_sending_without_reply?: boolean;
}

export interface TgChatMember {
  status: "creator" | "administrator" | "member" | "restricted" | "left" | "kicked";
  user: TgUser;
}

export interface TgFile {
  file_id: string;
  file_unique_id: string;
  file_size?: number;
  file_path?: string;
}

export interface TgApiResponse<T> {
  ok: boolean;
  result?: T;
  error_code?: number;
  description?: string;
  parameters?: {
    migrate_to_chat_id?: number;
    retry_after?: number;
  };
}
