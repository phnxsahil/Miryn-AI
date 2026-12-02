import type { Metadata } from "next";
import LandingNav from "../landing/LandingNav";
import landing from "../landing/LandingPage.module.css";
import styles from "./Changelog.module.css";

export const metadata: Metadata = {
  title: "What's New — Miryn AI",
  description:
    "A running log of what changed in Miryn and when: new capabilities, fixes, and reliability work, newest first.",
};

type Entry = {
  version: string;
  date: string;
  title: string;
  live?: boolean;
  points: string[];
};

const entries: Entry[] = [
  {
    version: "v0.8.9",
    date: "December 2, 2026",
    title: "Server support for push check-ins from the Android app",
    live: true,
    points: [
      "The backend can now register an Android device for push notifications and send one fixed, generic line (\"Miryn has something for you.\") when a check-in is ready. No chat or memory text is ever put in a push.",
      "It only applies to people who turn on the check-in reminder in the app, honours that setting, and drops a device token when you sign out or deactivate your account. Registering and removing a token was checked on a fictional test account against the live server.",
      "Not yet verified: an actual push arriving on a real phone. The Android app build that registers devices has not been tried on a phone yet.",
    ],
  },
  {
    version: "v0.8.8",
    date: "November 28, 2026",
    title: "Replies see the current conversation; deleted content stays out of the prompt",
    live: true,
    points: [
      "Miryn's reply prompt used to carry only long-term memories and stable facts, so the model could not see the message before yours unless memory retrieval happened to surface it. The prompt now includes the last few turns of the ongoing conversation (up to 10, trimmed), so pronouns, corrections and follow-ups can resolve against what was actually just said.",
      "Privacy guards ship with it: messages you delete and conversations you delete are excluded before anything reaches the model, and posting to a deleted conversation is refused instead of resurrecting its history into a reply.",
      "Checked with the full offline test suite (334 tests, no live model calls) and a small two-scenario live comparison on a fictional account, one scenario judged blind. Both preferred the new behavior; two scenarios is directional evidence, not a measured quality figure. No extra model call was added per reply; prompts are slightly longer.",
    ],
  },
  {
    version: "v0.8.7",
    date: "November 26, 2026",
    title: "Timezone fallback: an unrecognised timezone is treated as unknown",
    live: true,
    points: [
      "If a timezone value could not be recognised, Miryn used to tell the model it was the user's local time in UTC. It now treats that case like a missing timezone: the model is told the timezone is unknown and not to mention the time of day.",
      "Recognised timezones and missing timezones behave as before. This fixes the unrecognised-value case only; no new timezone data is stored.",
      "Checked with offline tests only, no model calls. This is a small correctness fix, not a measured change in reply quality.",
    ],
  },
  {
    version: "v0.8.6",
    date: "November 25, 2026",
    title: "Settings and privacy wording: deactivate, not delete",
    live: true,
    points: [
      "Settings now says \"Deactivate account\" instead of \"Delete account\", and the confirmation word is DEACTIVATE. The button does what it always did: it deactivates the account and signs you out. Your stored conversations and memories are not erased by it.",
      "The Export data and Clear conversations hints, the privacy page and the docs now describe what those actions do: deleted memories stop being shown or retrieved as memories, and facts or patterns already drawn from them may remain. Clear conversations hides past conversations from the app.",
      "Wording and layout only (including a stacked layout on narrow screens). No behaviour, storage or data handling changed, and no hard-delete or erase option was added.",
    ],
  },
  {
    version: "v0.8.5",
    date: "November 13, 2026",
    title: "Open loops: extract pending items instead of topic labels",
    live: true,
    points: [
      "The Identity page's Open loops list used to fill up with topic labels (for example \"career\" or \"moving\") that were never resolved. For new conversations, Miryn now asks its existing memory extraction step for pending items, such as a decision you have not made yet, and saves those instead of topic labels, up to three per conversation. The extraction is a model output, so it can still save an item that is not really pending or miss one that is.",
      "No extra model call was added. The extraction reply is allowed to be longer (token limit raised from 300 to 400), so generation length and usage can vary a little; this is not a cost guarantee.",
      "Open loops already saved are left as they are; they are not rewritten or removed.",
      "Tested only on a fictional test account with two conversations: one stating two undecided items (both were saved as open loops) and one casual message (nothing was added). This is a small check, not a measured accuracy figure.",
      "Also pinned a background-worker dependency so fresh backend builds start reliably.",
    ],
  },
  {
    version: "v0.8.4",
    date: "November 2, 2026",
    title: "Recall quality: no hash-noise matches, relevant facts first",
    live: true,
    points: [
      "When Gemini embeddings are unavailable, Miryn stores a deterministic hash placeholder vector. Semantic recall no longer matches against those placeholders, and when the current question itself can only be hash-encoded, semantic recall pauses instead of ranking memories by noise; recall then relies on recency and importance only.",
      "The facts Miryn keeps in mind while replying are now scored by word-overlap relevance to your current message plus importance, instead of importance alone, so a much more important fact still outranks a weakly relevant one. Word overlap is not semantic understanding: paraphrases and Hinglish-English mixes can miss a relevant fact, and then ordering falls back to importance. This ranking change is a heuristic, not a measured conversation-quality improvement.",
      "Placeholder vectors already stored are excluded from matching but not re-embedded; a re-embedding pass needs provider calls and has not run.",
      "Added an offline retrieval evaluation harness with fictional fixtures that replays the production ranking rules, so ranking changes can be regression-tested without real chats. Production embedding quality is not yet measured with real Gemini vectors; harness results are synthetic-fixture checks, not measurements of real conversations.",
    ],
  },
  {
    version: "v0.8.3",
    date: "November 2, 2026",
    title: "Memory recall safeguard",
    live: true,
    points: [
      "Added a safeguard to memory recall: if a very large share of recent-conversation context ever filled all 5 context slots, up to 2 slots stay reserved for saved memories. In today's chat paths those recent-message entries are not written this way, so this is protection against a possible edge case, not a fix for a problem we saw in real use.",
      "The number of reserved slots is an engineering judgment call, not a measured quality improvement. It is covered by offline tests that check the slot logic only; they do not measure answer quality.",
    ],
  },
  {
    version: "v0.8.2",
    date: "November 2, 2026",
    title: "Claude adapter merged, not enabled",
    points: [
      "The code that lets Miryn use Claude as a chat model is now merged. It is not switched on: no Claude key or settings have been added, so nothing is sent to Claude.",
      "Before any Claude call, the code checks a spend limit and sets aside that call's maximum possible cost. With no limit configured, calls are refused. This is a safeguard in our code, not a guarantee from the billing provider.",
      "Research notes (not a product feature): we tested whether a learned model could rank memories better than today's hand-tuned scoring, using made-up conversations only. The gain over plain semantic matching was small, so nothing is shipping from it.",
    ],
  },
  {
    version: "v0.8.1",
    date: "November 1, 2026",
    title: "What's New version log",
    points: [
      "Added this What's New page, a single running log of what changed and when, linked from the main navigation.",
    ],
  },
  {
    version: "v0.8.0",
    date: "October 30–31, 2026",
    title: "Landing refresh and a memory reliability round",
    points: [
      "New landing design with light and dark themes, landscape illustrations, themed legal pages and a consistent wordmark.",
      "India-focused Terms and Privacy rewrite: plain-language terms, public privacy and grievance contact.",
      "Added privacy-limited public-page analytics collection; no chat content is tracked.",
      "Improved filtering of recall-style questions and hypotheticals (\"what do you remember about...?\", Hinglish \"kya ...?\") so they are far less likely to be stored as memories, while facts embedded in them are still kept. Coverage keeps widening; unusual phrasings can still slip through.",
      "Corrections get a typed path: when you tell Miryn something changed (\"actually I moved to Bangalore\"), a supersession engine links the new fact to the old one and keeps an encrypted audit trail. The engine ships in production behind a feature flag, still off by default while validation finishes.",
      "Conversation-list timestamps now carry an explicit UTC offset, so chats no longer slide into \"Yesterday\" around local midnight.",
      "Sign-in and sign-up show the server's actual error message instead of a generic \"session expired\", and a failed credential attempt no longer clears a stored session.",
      "New offline evaluation suite for the memory heuristics, with regression tests pinning every false-positive class found during independent review.",
    ],
  },
  {
    version: "v0.7.0",
    date: "October 26–29, 2026",
    title: "Safety foundation and companion fixes",
    points: [
      "Safety overrides now apply across all companion personas, with a buffered reply reveal and no model retry after a safety block.",
      "Your chosen companion (Warm, Mirror, Coach) now persists reliably instead of reverting, and saving personalization no longer wipes learned beliefs.",
      "Google sign-in moved to a new OAuth client after the old project's origin mismatch.",
    ],
  },
  {
    version: "v0.6.0",
    date: "October 18–20, 2026",
    title: "Public launch",
    points: [
      "Miryn went live for everyone: free deployment on Vercel (frontend), Render (backend) and Neon (database), with signup and Google sign-in working end to end.",
      "Reply completion fix: AI answers no longer cut off mid-thought.",
      "New-account correctness pass: real identity progress, accurate personalization state, no demo placeholders.",
      "One shared visual language across the app, with the wave logo consistent everywhere.",
      "Persona voices reworked so Warm, Mirror and Coach actually sound different.",
    ],
  },
  {
    version: "v0.5.0",
    date: "October 7–10, 2026",
    title: "Native landing and a memory capture round",
    points: [
      "New native landing page: nav, hero, about, features, stats, charts, capabilities, insights, FAQ and contact, plus performance passes (WebP assets, lazy loading, cheaper blur).",
      "Broader memory capture: diet and allergies, birthdays, habits, training, relationships and stressors; importance scoring no longer saturates.",
      "Chat history pagination (latest 50, load earlier) and more readable memory labels and chat titles.",
      "Model-quota circuit breaker with a graceful busy reply instead of a failure.",
      "Mobile pass: touch targets, text sizes, settings tabs, onboarding overflow.",
      "Sanctuary clarity now derives from real signals.",
    ],
  },
  {
    version: "v0.4.0",
    date: "June 8, 2026",
    title: "ML retrieval upgrade",
    points: [
      "ML ranking model for memory retrieval merged, with a bulk-insert optimisation for identity evolution logs.",
    ],
  },
  {
    version: "v0.3.0",
    date: "May 2026",
    title: "Demo stabilisation",
    points: [
      "Backend and frontend finalised for demo, with SQLite migrations.",
      "Studio Charcoal visual overhaul and production stability fixes.",
      "Chat UI refactor and security fixes in demo cleanup logic.",
    ],
  },
  {
    version: "v0.2.0",
    date: "April 2026",
    title: "Memory ranking and analytics",
    points: [
      "Memory ranking model and evaluation metrics land in the repository.",
      "Data logging with emotion and identity analytics.",
      "Render deployment configuration and MVP fixes.",
    ],
  },
  {
    version: "v0.1.0",
    date: "March 2026",
    title: "Foundations",
    points: [
      "First full app sync: streaming chat, onboarding flow and the identity engine.",
      "Conversation list with LLM-generated titles.",
      "Health checks for the PostgreSQL and Redis backends.",
    ],
  },
];

export default function ChangelogPage() {
  return (
    <div className={landing.landing}>
      <LandingNav />
      <main className={styles.changelog}>
        <header className={styles.head}>
          <p className={styles.eyebrow}>Version Log</p>
          <h1 className="font-editorial">What&apos;s New</h1>
          <p className={styles.sub}>
            A running log of what changed and when, newest first.
          </p>
        </header>

        <ol className={styles.entries}>
          {entries.map((entry) => (
            <li key={entry.version} className={styles.entry}>
              <p className={styles.date}>
                {entry.version} · {entry.date}
              </p>
              <h2 className={`font-editorial ${styles.title}`}>
                {entry.title}
                {entry.live ? <span className={styles.livePill}>Live</span> : null}
              </h2>
              <ul className={styles.points}>
                {entry.points.map((point) => (
                  <li key={point}>{point}</li>
                ))}
              </ul>
            </li>
          ))}
        </ol>

        <p className={styles.note}>
          Version numbers were assigned retroactively in November 2026 to group
          milestone changes; releases were not tagged at the time. Dates follow
          the repository history.
        </p>
      </main>
    </div>
  );
}
