import { Download } from "lucide-react";
import Reveal from "./Reveal";

const APK_URL = "https://sharmasahil.me/downloads/miryn-0.5.5-14-arm64.apk";

const facts = [
  ["Version", "0.5.5"],
  ["Download", "19 MB"],
  ["Runs on", "Android, arm64"],
  ["Status", "Testing build"],
] as const;

export default function AppSection() {
  return (
    <section id="app" className="relative isolate overflow-clip mx-auto max-w-6xl px-5 py-20 sm:px-8 lg:py-28">
      <Reveal>
        <p className="section-eyebrow section-eyebrow--capabilities"><i />MIRYN FOR ANDROID</p>
        <h2 className="mt-5 max-w-3xl font-editorial text-4xl leading-tight tracking-[-0.04em] sm:text-6xl">The same thread, in your pocket</h2>
      </Reveal>

      <Reveal className="mt-10 grid gap-12 rounded-[2rem] border border-white/10 bg-[#151515] p-6 sm:p-10 lg:grid-cols-[1.15fr_.85fr] lg:items-center lg:p-12">
        <div>
          <p className="max-w-xl text-base leading-8 text-[#A3A3A3] sm:text-lg">
            The Android app signs in to the same account as the web app, so the memories, the identity profile and the open loops are the ones you already have. Talk on your phone in the evening, open the web app the next morning, and it carries over.
          </p>

          <div className="mt-8 flex flex-col items-start gap-3 sm:flex-row sm:items-center">
            <a href={APK_URL} className="inline-flex min-h-12 items-center justify-center gap-3 rounded-full bg-[#FAFAFA] px-6 font-editorial text-base text-[#0A0A0A] transition-transform hover:-translate-y-0.5">
              <Download className="h-4 w-4" aria-hidden="true" /> Download the APK
            </a>
            <a href="/signup" className="inline-flex min-h-12 items-center justify-center gap-2 rounded-full border border-white/15 px-6 font-editorial text-base text-[#FAFAFA] transition-colors hover:border-white/50">
              Or use it in the browser <span aria-hidden="true">→</span>
            </a>
          </div>

          <p className="mt-6 max-w-lg text-xs leading-6 text-[#525252]">
            This is a testing build, not a Play Store release. Android will ask you to allow installs from your browser the first time. Sign-in and chat are still being checked on real phones, so expect rough edges. There is no iPhone build to install yet.
          </p>

          <dl className="mt-8 grid grid-cols-2 gap-x-6 gap-y-4 border-t border-white/10 pt-6 sm:grid-cols-4">
            {facts.map(([label, value]) => (
              <div key={label}>
                <dt className="text-[11px] uppercase tracking-[0.16em] text-[#525252]">{label}</dt>
                <dd className="mt-1.5 text-sm text-[#FAFAFA]">{value}</dd>
              </div>
            ))}
          </dl>
        </div>

        <div className="mx-auto w-full max-w-[260px]">
          <div className="rounded-[2.4rem] border border-white/15 bg-black/30 p-2.5 shadow-2xl shadow-black/40">
            <div className="overflow-hidden rounded-[1.9rem] bg-[#111] px-4 pb-5 pt-4">
              <div className="mx-auto mb-4 h-1 w-10 rounded-full bg-white/15" aria-hidden="true" />
              <div className="flex items-center gap-2.5 border-b border-white/10 pb-3">
                <span className="h-8 w-8 rounded-full bg-gradient-to-br from-[#d4ffe9] to-[#6a7aff]" aria-hidden="true" />
                <div>
                  <p className="text-sm text-[#FAFAFA]">Miryn</p>
                  <p className="text-[10px] text-[#525252]">carrying the thread</p>
                </div>
              </div>
              <p className="mt-5 font-editorial text-[19px] leading-snug text-[#FAFAFA]">You said the interview was Thursday. How did it go?</p>
              <div className="mt-4 flex flex-wrap gap-1.5">
                <span className="rounded-full bg-white/[0.07] px-2.5 py-1 text-[10px] text-[#A3A3A3]">🧠 Core memory</span>
                <span className="rounded-full bg-white/[0.07] px-2.5 py-1 text-[10px] text-[#A3A3A3]">🌙 From last week</span>
              </div>
              <div className="mt-5 flex items-center gap-2 rounded-full border border-white/10 bg-black/20 px-3 py-2 text-[11px] text-[#525252]">
                <span>Reply to Miryn</span>
                <span className="ml-auto text-[#A3A3A3]" aria-hidden="true">↑</span>
              </div>
            </div>
          </div>
        </div>
      </Reveal>
    </section>
  );
}
