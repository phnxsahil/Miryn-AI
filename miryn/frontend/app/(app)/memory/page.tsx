"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Plus, Search, Trash2, X } from "lucide-react";
import { api, isTransientApiError } from "@/lib/api";
import RetryAction from "@/components/ui/RetryAction";
import type { MemoryItem, MemorySnapshot } from "@/lib/types";
import { getErrorMessage } from "@/lib/utils";

type Filter = "all" | "core" | "episodic" | "emotions";
export default function MemoryPage() {
  const [snapshot, setSnapshot] = useState<MemorySnapshot>({ facts: [], emotions: [], recent: [] });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [hasLoaded, setHasLoaded] = useState(false);
  const loadVersion = useRef(0);
  const [actionError, setActionError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [adding, setAdding] = useState(false);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const load = useCallback(async () => {
    const version = ++loadVersion.current;
    setLoading(true);
    try {
      const next = await api.getMemory();
      if (version !== loadVersion.current) return;
      setSnapshot(next);
      setHasLoaded(true);
      setError(null);
    } catch (cause) {
      if (version !== loadVersion.current) return;
      if (!isTransientApiError(cause)) {
        setSnapshot({ facts: [], emotions: [], recent: [] });
        setHasLoaded(false);
      }
      setError(cause);
    } finally {
      if (version === loadVersion.current) setLoading(false);
    }
  }, []);
  useEffect(() => {
    void load();
    return () => {
      // Invalidate any in-flight load, including a retry started after mount.
      // eslint-disable-next-line react-hooks/exhaustive-deps
      loadVersion.current++;
    };
  }, [load]);

  const all = useMemo(() => {
    const byId = new Map<string, MemoryItem>();
    [...snapshot.facts, ...snapshot.emotions].forEach((item) => byId.set(item.id, item));
    return [...byId.values()].sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime());
  }, [snapshot]);
  const emotionIds = useMemo(() => new Set(snapshot.emotions.map((item) => item.id)), [snapshot.emotions]);
  const visible = all.filter((item) => {
    if (filter === "emotions" && !emotionIds.has(item.id)) return false;
    if (filter === "core" && item.memory_tier !== "core") return false;
    if (filter === "episodic" && item.memory_tier !== "episodic") return false;
    return item.content?.toLowerCase().includes(search.trim().toLowerCase());
  });

  const addMemory = async () => {
    if (!draft.trim() || saving || loading || error || !hasLoaded) return;
    setSaving(true);
    setActionError(null);
    try {
      await api.createMemory({ content: draft.trim(), memory_tier: "core" });
      setDraft("");
      setAdding(false);
      await load();
    } catch (cause) { setActionError(getErrorMessage(cause, "Could not save this memory.")); }
    finally { setSaving(false); }
  };
  const removeMemory = async (id: string) => {
    if (loading || error || !hasLoaded || deletingId) return;
    setDeletingId(id);
    setActionError(null);
    try {
      await api.deleteMemory(id);
      // Don't redisplay a just-deleted memory if the follow-up read fails.
      setSnapshot((current) => ({
        facts: current.facts.filter((item) => item.id !== id),
        emotions: current.emotions.filter((item) => item.id !== id),
        recent: current.recent.filter((item) => item.id !== id),
      }));
      await load();
    } catch (cause) { setActionError(getErrorMessage(cause, "Could not delete this memory.")); }
    finally { setDeletingId(null); }
  };

  return (
    <div className="mx-auto w-full max-w-3xl space-y-8 px-5 py-8 text-[color:var(--theme-text)] md:px-8 md:py-12">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div><h1 className="font-editorial text-3xl md:text-4xl">Memory</h1><p className="mt-2 max-w-xl text-sm leading-6 text-[color:var(--theme-muted)]">Review the context Miryn has kept from your conversations. You can add or remove a memory here.</p></div>
        <button type="button" onClick={() => setAdding((value) => !value)} disabled={loading || Boolean(error) || !hasLoaded} className="inline-flex items-center gap-2 rounded-xl bg-[color:var(--theme-accent)] px-4 py-2.5 text-sm font-medium text-[color:var(--theme-accent-contrast)]"><Plus size={16} /> Add memory</button>
      </header>
      {adding && <div className="space-y-3 rounded-2xl border border-[color:var(--theme-border)] bg-[color:var(--theme-surface)] p-4">
        <div className="flex justify-between"><label htmlFor="memory-draft" className="text-sm font-medium">What should Miryn remember?</label><button type="button" onClick={() => setAdding(false)} aria-label="Close"><X size={16} /></button></div>
        <textarea id="memory-draft" value={draft} onChange={(event) => setDraft(event.target.value)} rows={3} className="w-full resize-y rounded-xl border border-[color:var(--theme-border)] bg-[color:var(--theme-input)] p-3 text-sm outline-none focus:border-[color:var(--theme-accent)]" />
        <button type="button" onClick={addMemory} disabled={saving || loading || Boolean(error) || !draft.trim()} className="rounded-lg bg-[color:var(--theme-accent)] px-4 py-2 text-sm font-medium text-[color:var(--theme-accent-contrast)] disabled:opacity-50">{saving ? "Saving…" : "Save memory"}</button>
      </div>}
      {actionError && <p role="alert" className="text-sm text-[color:var(--theme-danger-text)]">{actionError}</p>}
      <div className="flex flex-wrap gap-3">
        <label className="relative min-w-48 flex-1"><Search size={16} className="absolute left-3 top-3 text-[color:var(--theme-muted)]" /><span className="sr-only">Search memories</span><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search memories" className="w-full rounded-xl border border-[color:var(--theme-border)] bg-[color:var(--theme-input)] py-2.5 pl-9 pr-3 text-sm outline-none focus:border-[color:var(--theme-accent)]" /></label>
        <div className="flex flex-wrap gap-1" role="group" aria-label="Memory filter">{(["all", "core", "episodic", "emotions"] as Filter[]).map((value) => <button type="button" key={value} onClick={() => setFilter(value)} aria-pressed={filter === value} className={`rounded-lg px-3 py-2 text-sm capitalize ${filter === value ? "bg-[color:var(--theme-card)] text-[color:var(--theme-text)]" : "text-[color:var(--theme-muted)] hover:bg-[color:var(--theme-overlay)]"}`}>{value}</button>)}</div>
      </div>
      {error ? <div role="alert" className="space-y-3 text-sm"><p>{getErrorMessage(error, "Could not load your memories.")}</p>{hasLoaded && <p>Showing the last loaded memories. They may be out of date.</p>}<RetryAction error={error} busy={loading} onRetry={() => void load()} className="text-[color:var(--theme-accent)] underline disabled:opacity-50" /></div> : null}
      {loading && <p role="status" className="text-sm text-[color:var(--theme-muted)]">{hasLoaded ? "Refreshing memories…" : "Loading memories…"}</p>}
      {hasLoaded && (visible.length === 0 ? <p className="py-12 text-sm text-[color:var(--theme-muted)]">{filter === "core" ? "Nothing in core yet. Miryn promotes important facts here." : all.length ? "No memories match this view." : "Nothing here yet. Miryn adds what matters (who you are, people, goals, big moments) as you chat."}</p> : <ul className="divide-y divide-[color:var(--theme-border)]">{visible.map((item) => <li key={item.id} className="group flex gap-4 py-5">
        <div className="min-w-0 flex-1"><p className="whitespace-pre-wrap break-words text-[15px] leading-7">{item.content || "Memory without text"}</p><p className="mt-2 text-xs text-[color:var(--theme-muted)]">{item.memory_tier === "core" ? "Remembered" : item.memory_tier === "episodic" ? "Recent" : (item.memory_tier || "Memory").replace(/^./, (letter) => letter.toUpperCase())} · {new Date(item.created_at).toLocaleDateString()}</p></div>
        <button type="button" onClick={() => void removeMemory(item.id)} disabled={Boolean(deletingId) || loading || Boolean(error)} aria-label="Delete memory" className="self-start flex h-10 w-10 items-center justify-center rounded-lg p-2 text-[color:var(--theme-muted)] hover:bg-[color:var(--theme-overlay)] hover:text-[color:var(--theme-danger-text)] disabled:opacity-50"><Trash2 size={16} /></button>
      </li>)}</ul>)}
    </div>
  );
}
