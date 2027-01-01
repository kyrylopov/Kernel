import type { Attachment } from "../chatApi";
import type { Model } from "../ModelGrid";

export type Project = {
  id: string;
  name: string;
  path: string;
  read_only?: boolean;
  missing?: boolean;
  task_count?: number;
  error?: string;
};
export type TaskSummary = {
  id: string;
  title: string;
  updated?: number;
  message_count?: number;
  change_count?: number;
};
export type Action = {
  id: string;
  tool: string;
  status: string;
  title?: string;
  args?: Record<string, unknown>;
  result?: string;
  diff?: string | null;
  duration?: number;
  approval?: number;
};
export type Entry = {
  id?: string;
  role: "user" | "assistant" | "action" | "status";
  text: string;
  action?: Action;
  images?: string[];
  image_names?: string[];
  files?: { name: string }[];
  duration?: number;
  approval?: number;
  speed?: number;
  tokens?: number;
};
export type FileChange = {
  id: string;
  path: string;
  new_path?: string | null;
  kind: string;
  added: number;
  removed: number;
  reverted: boolean;
  state?: "applied" | "prepared" | "reverting" | "reverted" | "failed";
};
export type Task = TaskSummary & {
  project_id: string;
  messages: Entry[];
  changes: FileChange[];
};
export type TreeItem = {
  name: string;
  path: string;
  dir: boolean;
  depth: number;
  size?: number;
  secret?: boolean;
};
export type Limits = {
  attachment_bytes: number;
  total_attachment_bytes: number;
  count: number;
  task_bytes: number;
  text_chars: number;
};
export type Level = "low" | "medium" | "high" | "max";
export type CodeModel = Model & { installed_id?: string | null };
export type Capabilities = {
  thinking: boolean;
  tools: boolean;
  vision: boolean;
  unknown: boolean;
  model?: string | null;
};
type OpenProject = {
  project: Project;
  tasks: TaskSummary[];
  /* paths of task files that could not be read; they stay on disk untouched */
  damaged_tasks?: string[];
  task?: Task | null;
};
type Bootstrap = {
  projects: Project[];
  active_project_id: string | null;
  tasks: TaskSummary[];
  damaged_tasks?: string[];
  active_task_id?: string | null;
  model: string | null;
  limits: Limits;
  ollama: { running: boolean };
};

export type Reply<T extends object = object> =
  | ({ ok: true; error?: string | null } & T)
  | { ok: false; error?: string | null; cancelled?: boolean; replaced?: boolean };
type Rpc<T extends object = object> = Promise<Reply<T>>;

// Match the public Python bridge, including optional parameters. Opening an
// arbitrary path is deliberately not a WebView capability.
export interface CodeBridge {
  code_bootstrap(): Rpc<Bootstrap>;
  code_pick_project_folder(): Rpc<OpenProject>;
  /* agree to open the folder just picked, although it replaced the known one */
  code_confirm_project_folder(): Rpc<OpenProject>;
  code_close_project(project: string): Rpc;
  code_select_project(project: string): Rpc<OpenProject>;
  code_set_read_only(project: string, readOnly: boolean): Rpc<{ read_only: boolean }>;
  code_project_tree(
    project: string,
  ): Rpc<{ tree: TreeItem[]; errors?: string[] }>;
  code_read_file(
    project: string,
    path: string,
  ): Rpc<{ text: string; truncated?: boolean }>;
  code_create_task(project: string, title?: string | null): Rpc<{ task: Task }>;
  code_select_task(project: string, task: string): Rpc<{ task: Task }>;
  code_get_task(project: string, task: string): Rpc<{ task: Task }>;
  code_rename_task(
    project: string,
    task: string,
    title: string,
  ): Rpc<{ task: Task }>;
  code_delete_task(project: string, task: string): Rpc<{ archived: boolean }>;
  code_preview_archives(
    project: string,
    task: string | null,
  ): Rpc<{ count: number; bytes: number; request_id: string | null; skipped: number }>;
  code_purge_archives(
    project: string,
    request: string,
    approved: boolean,
  ): Rpc<{ removed: number }>;
  code_clear_history(project: string, task: string): Rpc<{ task: Task }>;
  code_set_model(id: string): Rpc<{ model: string }>;
  code_model_capabilities(model?: string | null): Rpc<Capabilities>;
  code_get_model(): Rpc<{ model: string | null }>;
  code_refresh_models(): Rpc<{
    models: CodeModel[];
    running: boolean;
    installed?: string[];
  }>;
  code_send(
    project: string,
    task: string,
    text: string,
    attachments?: Attachment[],
  ): Rpc<{ task_id: string; run_id: string; display_text?: string }>;
  code_stop(task: string): Rpc<{ stopped: boolean }>;
  code_approve(request: string, approved: boolean): Rpc;
  code_run_command(
    project: string,
    command: string,
  ): Rpc<{ command_id: string; run_id?: string }>;
  code_stop_command(command: string): Rpc;
  code_terminal_output(command: string): Rpc<{ text: string; done: boolean }>;
  code_list_changes(
    project: string,
    task: string,
  ): Rpc<{ changes: FileChange[] }>;
  code_get_diff(
    project: string,
    task: string,
    change: string,
  ): Rpc<{ diff: string; change?: FileChange }>;
  code_revert_change(project: string, task: string, change: string): Rpc;
}

type Owner = {
  project_id: string | null;
  task_id: string | null;
  run_id: string | null;
  seq?: number;
};
export type Approval = Owner & {
  request_id: string;
  expires_at: number;
  kind: string;
  title: string;
  details: string;
  payload?: Record<string, unknown>;
};
export type Context = Owner & {
  used: number | null;
  context_limit: number;
  exact: boolean;
  model: string;
  done_reason?: string | null;
};
export interface CodeEvents {
  code_project_changed: { project?: Project; closed?: string };
  code_task_changed: { project_id: string; task: TaskSummary };
  code_task_deleted: { project_id: string; task_id: string };
  code_changes_changed: { project_id: string; task_id: string };
  code_agent_status: Owner & { stage: string };
  code_agent_text: Owner & {
    text: string;
    duration?: number;
    final?: boolean;
    message_id?: string;
  };
  code_agent_action: Owner &
    Omit<Action, "id"> & { action_id: string; excerpt?: string };
  code_agent_error: Owner & { error: string };
  code_agent_done: Owner & {
    ok: boolean;
    stopped?: boolean;
    error?: string;
    active?: number;
    elapsed?: number;
    approval?: number;
    reason?: string;
    speed?: number | null;
    eval_count?: number | null;
    eval_seconds?: number | null;
  };
  code_context: Context;
  code_approval_request: Approval;
  code_terminal_started: Owner & {
    command_id: string;
    command: string;
    label?: string | null;
  };
  code_terminal_output: Owner & {
    command_id: string;
    stream: string;
    text: string;
  };
  code_terminal_done: Owner & {
    command_id: string;
    code: number | null;
    read_error?: boolean;
    cleanup_error?: boolean;
    timed_out?: boolean;
    cancelled?: boolean;
    duration?: number;
  };
}

type BrowserEvents = { [K in keyof CodeEvents]: CustomEvent<CodeEvents[K]> };
declare global {
  interface WindowEventMap extends BrowserEvents {}
}
