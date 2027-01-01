"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import { Clinic, fetchClinics } from "@/lib/api";
import { checkMicrophone, ringTone } from "@/lib/audio";
import { LineController, LineStatus } from "@/lib/line";

const PUBLIC_KEY = process.env.NEXT_PUBLIC_VAPI_PUBLIC_KEY ?? "";
const ASSISTANT_ID = process.env.NEXT_PUBLIC_VAPI_ASSISTANT_ID ?? "";

const STATUS_LABEL: Record<LineStatus, string> = {
  idle: "Not on a call",
  ringing: "Ringing…",
  live: "On the call",
  switching: "Switching clinics…",
  ended: "Call ended",
  error: "Call failed",
};

function createController() {
  return new LineController({
    assistantId: PUBLIC_KEY ? ASSISTANT_ID : "",
    createVoice: async () => {
      // Loaded on demand: the SDK touches browser APIs and is only needed to call.
      const { default: Vapi } = await import("@vapi-ai/web");
      const vapi = new Vapi(PUBLIC_KEY);
      return {
        on: (event, listener) => vapi.on(event, listener),
        removeAllListeners: () => vapi.removeAllListeners(),
        start: (assistantId, overrides) => vapi.start(assistantId, overrides),
        stop: () => vapi.stop(),
        setMuted: (muted) => vapi.setMuted(muted),
      };
    },
    checkMicrophone,
    ringTone,
  });
}

function Timer({ since }: { since: number }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const tick = () => setSeconds(Math.max(0, Math.floor((Date.now() - since) / 1000)));
    const timer = setInterval(tick, 500);
    return () => clearInterval(timer);
  }, [since]);
  return (
    <span className="tabular-nums" aria-label="Call length">
      {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}
    </span>
  );
}

export default function CallScreen() {
  const [controller] = useState(createController);
  const line = useSyncExternalStore(controller.subscribe, controller.getSnapshot, controller.getSnapshot);
  const [clinics, setClinics] = useState<Clinic[] | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [waking, setWaking] = useState(false);

  const load = useCallback(
    () =>
      fetchClinics({ onSlow: () => setWaking(true) })
        .then((list) => {
          setClinics(list);
          setLoadError(false);
        })
        .catch(() => setLoadError(true))
        .finally(() => setWaking(false)),
    []
  );

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const onPageHide = () => controller.abandon();
    window.addEventListener("pagehide", onPageHide);
    return () => {
      window.removeEventListener("pagehide", onPageHide);
      controller.hangUp(); // leaving for another page of the app
    };
  }, [controller]);

  const busy = ["ringing", "live", "switching"].includes(line.status);
  const clinicName = clinics?.find((c) => c.id === line.clinicId)?.name ?? line.clinicName;

  return (
    <main className="mx-auto min-h-screen max-w-3xl space-y-6 p-6">
      <header className="flex items-baseline justify-between">
        <h1 className="text-2xl font-semibold">Elara</h1>
        <Link href="/chat" className="text-sm underline">
          Text chat (version 1)
        </Link>
      </header>

      <p className="text-sm">
        Pick a clinic and call it from your browser. Demo only: every patient is made up.
      </p>

      {(waking || line.waking) && (
        <p role="status" className="text-sm">
          Waking up the server. This can take a few seconds…
        </p>
      )}

      {loadError && (
        <p role="alert" className="text-sm">
          Couldn&apos;t load the clinics.{" "}
          <button type="button" className="underline" onClick={() => void load()}>
            Try again
          </button>
        </p>
      )}

      {!clinics && !loadError && <p className="text-sm">Loading clinics…</p>}

      <ul className="grid gap-3 sm:grid-cols-2">
        {clinics?.map((clinic) => (
          <li key={clinic.id} className="rounded border border-slate-300 p-4">
            <h2 className="font-semibold">{clinic.name}</h2>
            <p className="text-sm">{clinic.summary}</p>
            <button
              type="button"
              className="mt-3 rounded border border-slate-400 px-3 py-1 text-sm disabled:opacity-40"
              disabled={busy}
              onClick={() => void controller.call(clinic.id, clinic.name)}
            >
              Call {clinic.name}
            </button>
          </li>
        ))}
      </ul>

      <section aria-label="Call" className="space-y-3 rounded border border-slate-300 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p role="status" className="font-medium">
            {STATUS_LABEL[line.status]}
            {line.status !== "idle" && clinicName ? ` · ${clinicName}` : ""}
          </p>
          {line.status === "live" && line.liveSince !== null && (
            <Timer key={line.liveSince} since={line.liveSince} />
          )}
        </div>

        {line.notice && <p className="text-sm font-medium">{line.notice}</p>}
        {line.error && (
          <p role="alert" className="text-sm">
            {line.error}
          </p>
        )}

        {busy && (
          <div className="flex gap-2">
            <button
              type="button"
              className="rounded border border-slate-400 px-3 py-1 text-sm"
              onClick={() => controller.hangUp()}
            >
              Hang up
            </button>
            <button
              type="button"
              className="rounded border border-slate-400 px-3 py-1 text-sm disabled:opacity-40"
              disabled={line.status !== "live"}
              aria-pressed={line.muted}
              onClick={() => controller.toggleMute()}
            >
              {line.muted ? "Unmute" : "Mute"}
            </button>
          </div>
        )}

        <ol aria-live="polite" aria-label="Live captions" className="space-y-1 text-sm">
          {line.captions.map((caption, index) => (
            <li key={index} className={caption.final ? "" : "opacity-60"}>
              <strong>{caption.role === "agent" ? "Agent" : "You"}:</strong> {caption.text}
            </li>
          ))}
        </ol>
      </section>
    </main>
  );
}
