// One browser call at a time:
//   idle -> ringing -> live -> (switching -> ringing -> live) -> ended | error
//
// Switching clinics is a hang-up and a redial. The old call, its voice client and
// its line are all thrown away, so nothing said to one clinic reaches the next.

import {
  ApiError,
  OpenedLine,
  beaconEndLine,
  endLine,
  lineEventsUrl,
  openLine,
} from "./api";
import type { CallerId } from "./caller";

export type LineStatus = "idle" | "ringing" | "live" | "switching" | "ended" | "error";

export type Caption = {
  role: "agent" | "caller";
  text: string;
  final: boolean;
};

export type LineState = {
  status: LineStatus;
  clinicId: string | null;
  clinicName: string | null;
  captions: Caption[];
  muted: boolean;
  /** When the current call went live, in ms since the epoch. */
  liveSince: number | null;
  error: string | null;
  notice: string | null;
  /** True while the backend is slow to answer, usually because it was asleep. */
  waking: boolean;
};

/* eslint-disable @typescript-eslint/no-explicit-any -- the SDK types its events as any */
export type VoiceClient = {
  on(event: any, listener: (payload?: any) => void): unknown;
  removeAllListeners(): unknown;
  start(assistantId: string, overrides: Record<string, unknown>): Promise<unknown>;
  stop(): Promise<void> | void;
  setMuted(muted: boolean): void;
};

export type EventStream = {
  onmessage: ((event: { data: string }) => void) | null;
  close(): void;
};

export type LineDeps = {
  assistantId: string;
  /** A new client for every call. */
  createVoice: () => VoiceClient | Promise<VoiceClient>;
  /** Rejects if the microphone cannot be used. */
  checkMicrophone: () => Promise<void>;
  openLine?: typeof openLine;
  endLine?: typeof endLine;
  beaconEndLine?: typeof beaconEndLine;
  createEventStream?: (url: string) => EventStream;
  ringTone?: () => Promise<void>;
  now?: () => number;
  switchWaitMs?: number;
};

export const SWITCH_WAIT_MS = 4_000;
const MAX_CAPTIONS = 200;

const INITIAL: LineState = {
  status: "idle",
  clinicId: null,
  clinicName: null,
  captions: [],
  muted: false,
  liveSince: null,
  error: null,
  notice: null,
  waking: false,
};

export const MESSAGES = {
  micDenied: "Microphone access is blocked. Allow it in your browser's site settings, then call again.",
  micMissing: "No microphone was found. Connect one, then call again.",
  limit: "This demo's call limit has been reached. Please try again later.",
  voice: "The call couldn't connect. Please try again in a moment.",
  backend: "The service isn't answering. It may still be waking up, so please try again.",
  notConfigured: "Voice calling isn't set up on this deployment yet.",
};

function microphoneMessage(name: string): string | null {
  if (name.includes("NotAllowedError") || name.includes("SecurityError")) return MESSAGES.micDenied;
  if (name.includes("NotFoundError") || name.includes("NotReadableError")) return MESSAGES.micMissing;
  return null;
}

function openLineMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 429) return MESSAGES.limit;
    if (error.status === 404) return "That clinic is no longer on the network.";
  }
  return MESSAGES.backend;
}

export class LineController {
  private state: LineState = INITIAL;
  private listeners = new Set<() => void>();
  // Bumped whenever the current call is abandoned; late async work checks it.
  private generation = 0;
  private voice: VoiceClient | null = null;
  private stream: EventStream | null = null;
  private lineId: string | null = null;
  // Sent with every line this call opens, including after a switch.
  private caller: CallerId | undefined;
  private pendingSwitch: { to: string; agentSpoke: boolean; timer: ReturnType<typeof setTimeout> } | null = null;
  // Resolves once the previous voice client has shut down.
  private closing: Promise<void> = Promise.resolve();
  private deps: Required<LineDeps>;

  constructor(deps: LineDeps) {
    this.deps = {
      openLine,
      endLine,
      beaconEndLine,
      createEventStream: (url) => new EventSource(url) as unknown as EventStream,
      ringTone: async () => {},
      now: () => Date.now(),
      switchWaitMs: SWITCH_WAIT_MS,
      ...deps,
    };
  }

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): LineState => this.state;

  private set(patch: Partial<LineState>) {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((listener) => listener());
  }

  private get busy() {
    return ["ringing", "live", "switching"].includes(this.state.status);
  }

  async call(clinicId: string, clinicName: string, caller?: CallerId): Promise<void> {
    if (this.busy) return;
    this.caller = caller && { ...caller };
    await this.dial(clinicId, clinicName, null);
  }

  private async dial(clinicId: string, clinicName: string, notice: string | null): Promise<void> {
    const generation = ++this.generation;
    const stale = () => generation !== this.generation;
    this.set({ ...INITIAL, status: "ringing", clinicId, clinicName, notice });

    if (!this.deps.assistantId) return this.fail(MESSAGES.notConfigured);

    // Before opening a line, so a blocked microphone doesn't use up the call limit.
    try {
      await this.deps.checkMicrophone();
    } catch (error) {
      if (stale()) return;
      const name = error instanceof Error ? error.name : "";
      return this.fail(microphoneMessage(name) ?? MESSAGES.micMissing);
    }
    if (stale()) return;

    let line: OpenedLine;
    try {
      line = await this.deps.openLine(
        clinicId,
        {
          onSlow: () => {
            if (!stale()) this.set({ waking: true });
          },
        },
        this.caller
      );
    } catch (error) {
      if (!stale()) this.fail(openLineMessage(error));
      return;
    }
    if (stale()) return void this.deps.endLine(line.line_id);

    this.lineId = line.line_id;
    this.set({ waking: false, clinicName: line.clinic.name });
    this.follow(line.line_id, generation);

    try {
      await this.closing;
      const voice = await this.deps.createVoice();
      if (stale()) return;
      this.voice = voice;
      this.listen(voice, generation);
      const call = await voice.start(this.deps.assistantId, {
        // The restricted public key allows no other override.
        variableValues: { ...line.variables, line_id: line.line_id },
      });
      if (stale()) return void voice.stop();
      // The SDK reports a failure with an error event and a null result.
      if (!call) this.fail(MESSAGES.voice);
    } catch {
      if (!stale()) this.fail(MESSAGES.voice);
    }
  }

  private listen(voice: VoiceClient, generation: number) {
    const current = () => generation === this.generation;

    voice.on("call-start", () => {
      if (current() && this.state.status === "ringing") {
        this.set({ status: "live", liveSince: this.deps.now() });
      }
    });
    voice.on("call-end", () => {
      if (!current()) return;
      if (this.pendingSwitch) void this.completeSwitch();
      else this.finish({ status: "ended" });
    });
    voice.on("speech-start", () => {
      if (current() && this.pendingSwitch) this.pendingSwitch.agentSpoke = true;
    });
    voice.on("speech-end", () => {
      if (current() && this.pendingSwitch?.agentSpoke) void this.completeSwitch();
    });
    voice.on("message", (message: any) => {
      if (current()) this.caption(message);
    });
    voice.on("error", (error: any) => {
      if (!current()) return;
      const type = String(error?.type ?? "");
      const microphone = type.startsWith("microphone-preflight") ? microphoneMessage(type) : null;
      if (microphone) return this.fail(microphone);
      // Noise cancellation is optional, and errors during a live call are
      // followed by call-end if the call really is over.
      if (type.startsWith("audio-processing") || this.state.status !== "ringing") return;
      this.fail(MESSAGES.voice);
    });
  }

  private caption(message: any) {
    if (!message || !String(message.type).startsWith("transcript") || !message.transcript) return;
    const next: Caption = {
      role: message.role === "assistant" ? "agent" : "caller",
      text: String(message.transcript),
      final: message.transcriptType === "final",
    };
    const captions = [...this.state.captions];
    const last = captions[captions.length - 1];
    // A partial is replaced by the next partial or the final text from the same speaker.
    if (last && !last.final && last.role === next.role) captions[captions.length - 1] = next;
    else captions.push(next);
    this.set({ captions: captions.slice(-MAX_CAPTIONS) });
  }

  private follow(lineId: string, generation: number) {
    const stream = this.deps.createEventStream(lineEventsUrl(lineId));
    this.stream = stream;
    stream.onmessage = (event) => {
      if (generation !== this.generation) return;
      let data: { kind?: string; to?: string };
      try {
        data = JSON.parse(event.data);
      } catch {
        return;
      }
      // Without this the browser would reconnect to a closed line forever.
      if (data.kind === "end") stream.close();
      if (data.kind === "switch" && data.to) this.beginSwitch(data.to);
    };
  }

  /** Wait for the agent to finish saying goodbye, but not for long. */
  private beginSwitch(to: string) {
    if (this.pendingSwitch || !this.busy) return;
    this.pendingSwitch = {
      to,
      agentSpoke: false,
      timer: setTimeout(() => void this.completeSwitch(), this.deps.switchWaitMs),
    };
    this.set({ status: "switching" });
  }

  private async completeSwitch() {
    const pending = this.pendingSwitch;
    if (!pending) return;
    const closing = this.release();
    const generation = ++this.generation;
    this.set({ status: "switching", captions: [], liveSince: null, muted: false });
    await closing; // the old call must be gone before a new one starts
    if (generation !== this.generation) return;
    await this.deps.ringTone().catch(() => {});
    if (generation !== this.generation) return;
    await this.dial(pending.to, pending.to, "New line. Previous context discarded.");
  }

  /** Drop the current call: listeners first, so its last events are ignored. */
  private release(): Promise<void> {
    const previous = this.closing;
    this.closing = this.teardown().then(() => previous);
    return this.closing;
  }

  private async teardown(): Promise<void> {
    if (this.pendingSwitch) clearTimeout(this.pendingSwitch.timer);
    this.pendingSwitch = null;
    this.stream?.close();
    this.stream = null;
    const { voice, lineId } = this;
    this.voice = null;
    this.lineId = null;
    if (lineId) void this.deps.endLine(lineId);
    if (voice) {
      voice.removeAllListeners();
      voice.on("error", () => {}); // an unheard 'error' event would throw
      try {
        await voice.stop();
      } catch {
        // already gone
      }
    }
  }

  private finish(patch: Partial<LineState>) {
    this.generation++;
    void this.release();
    this.set({ liveSince: null, muted: false, waking: false, ...patch });
  }

  private fail(message: string) {
    this.finish({ status: "error", error: message });
  }

  hangUp(): void {
    if (this.busy) this.finish({ status: "ended" });
  }

  toggleMute(): void {
    if (this.state.status !== "live" || !this.voice) return;
    const muted = !this.state.muted;
    this.voice.setMuted(muted);
    this.set({ muted });
  }

  /** The tab is closing. */
  abandon(): void {
    if (this.lineId) this.deps.beaconEndLine(this.lineId);
    this.lineId = null;
    if (this.busy) this.finish({ status: "ended" });
  }
}
