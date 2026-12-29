export type SqlRow = Record<string, unknown>;

export interface SqlCursorLike {
  toArray(): SqlRow[];
}

export interface SqlStorageLike {
  exec(query: string, ...bindings: unknown[]): SqlCursorLike;
}

export interface CoordinatorRuntime {
  sql: SqlStorageLike;
  setAlarm(scheduledTime: number): Promise<void>;
  waitUntil(promise: Promise<unknown>): void;
  now(): number;
}
