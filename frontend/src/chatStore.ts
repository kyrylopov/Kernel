import type {
  Chat,
  Settings,
  DeveloperSettings,
  Attachment,
  Bootstrap,
  ChatEvent,
} from "./chatApi";
import type { Message } from "./ChatMessage";
import type { Model } from "./ModelGrid";
interface State {
  pendingSpeak: string | null;
  voiceOwner: string | null | undefined;
  bootstrap: Bootstrap | null;
  connectionPoll: number;
  /* how many history_changed events have come */
  historyEvents: number;
  settings: Settings;
  developerSettings: DeveloperSettings;
  chats: Chat[];
  models: Model[];
  history: Message[];
  chatId: string | null;
  editingMessage: {
    chatId: string | null;
    index: number;
    previousText: string;
    previousAttachments: Attachment[];
  } | null;
  attachments: Attachment[];
  attachmentDrafts: Map<string, Attachment[]>;
  taskId: string | null;
  generating: boolean;
  currentView: string;
  voiceStream: MediaStream | null;
  audioContext: AudioContext | null;
  processor: ScriptProcessorNode | null;
  voiceChunks: Float32Array[];
  fileReadPending: number;
  sendPending: boolean;
  pendingAttachments: Attachment[];
  earlyEvents: [string, ChatEvent][];
  genChatId: string | null;
  liveRaw: string;
  liveThinking: string;
  /* why the last request of a chat failed; shown while the chat has the same number of messages */
  chatErrors: Map<string | null, { length: number; text: string }>;
  voiceSource: MediaStreamAudioSourceNode | null;
  voiceRate: number;
  voiceSamples: number;
  voiceLimitHit: boolean;
  micStarting: boolean;
  micStopping: boolean;
  transcribing: boolean;
  modelPullId: string | null;
}
export const state: State = {
  pendingSpeak: null,
  voiceOwner: undefined,
  bootstrap: null,
  connectionPoll: 0,
  historyEvents: 0,
  settings: {},
  developerSettings: {},
  chats: [],
  models: [],
  history: [],
  chatId: null,
  editingMessage: null,
  attachments: [],
  attachmentDrafts: new Map<string, Attachment[]>(),
  taskId: null,
  generating: false,
  currentView: "chat",
  voiceStream: null,
  audioContext: null,
  processor: null,
  voiceChunks: [],
  fileReadPending: 0,
  sendPending: false,
  pendingAttachments: [],
  earlyEvents: [],
  genChatId: null,
  liveRaw: "",
  liveThinking: "",
  chatErrors: new Map(),
  voiceSource: null,
  voiceRate: 16000,
  voiceSamples: 0,
  voiceLimitHit: false,
  micStarting: false,
  micStopping: false,
  transcribing: false,
  modelPullId: null,
};

const listeners = new Set<() => void>();
let control = { stop: false };
export const sendControl = {
  read: () => control,
  subscribe(listener: () => void) {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  },
};
export function setSendState(stop: boolean) {
  control = { stop };
  listeners.forEach((listener) => listener());
}
export function beginGeneration(result: { task_id: string; chat_id: string }) {
  state.taskId = result.task_id;
  state.chatId = result.chat_id || state.chatId;
  state.genChatId = state.chatId;
  state.chatErrors.delete(state.chatId);
  state.generating = true;
  state.liveRaw = "";
  state.liveThinking = "";
}
export function finishGeneration() {
  state.taskId = null;
  state.generating = false;
  state.genChatId = null;
  state.liveRaw = "";
  state.liveThinking = "";
}
