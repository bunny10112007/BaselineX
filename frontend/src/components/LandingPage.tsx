import React, { useState } from "react";
import {
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  GitPullRequest,
  ShieldCheck,
  X,
} from "lucide-react";

interface LandingPageProps {
  allowSignup: boolean;
  authRequired: boolean;
  onSignIn: () => void;
  onCreateAccount: () => void;
  onExploreDemo?: () => void;
}

export const LandingPage: React.FC<LandingPageProps> = ({
  allowSignup,
  authRequired,
  onSignIn,
  onCreateAccount,
  onExploreDemo,
}) => {
  const [drawerOpen, setDrawerOpen] = useState(false);

  return (
    <div className="relative min-h-screen w-full overflow-hidden bg-[#0A0A0C] text-zinc-100 flex flex-col justify-between select-none">
      {/* Full-bleed concentric elliptical geometric backdrop */}
      <svg
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 h-full w-full"
        viewBox="0 0 1440 900"
        preserveAspectRatio="xMidYMid slice"
        fill="none"
      >
        <defs>
          <radialGradient id="bx-radial-emerald" cx="50%" cy="56%" r="55%">
            <stop offset="0%" stopColor="#10b981" stopOpacity="0.09" />
            <stop offset="48%" stopColor="#6366f1" stopOpacity="0.06" />
            <stop offset="100%" stopColor="#0A0A0C" stopOpacity="0" />
          </radialGradient>
          <radialGradient id="bx-radial-top" cx="50%" cy="18%" r="48%">
            <stop offset="0%" stopColor="#6366f1" stopOpacity="0.08" />
            <stop offset="100%" stopColor="#0A0A0C" stopOpacity="0" />
          </radialGradient>
        </defs>

        <rect width="1440" height="900" fill="url(#bx-radial-top)" />
        <rect width="1440" height="900" fill="url(#bx-radial-emerald)" />

        {/* Concentric elliptical orbital hairlines */}
        <ellipse
          cx="720"
          cy="470"
          rx="270"
          ry="165"
          stroke="#6366f1"
          strokeOpacity="0.18"
          strokeWidth="1"
        />
        <ellipse
          cx="720"
          cy="470"
          rx="420"
          ry="255"
          stroke="#10b981"
          strokeOpacity="0.14"
          strokeWidth="1"
        />
        <ellipse
          cx="720"
          cy="470"
          rx="590"
          ry="355"
          stroke="#6366f1"
          strokeOpacity="0.11"
          strokeWidth="1"
        />
        <ellipse
          cx="720"
          cy="470"
          rx="770"
          ry="460"
          stroke="#10b981"
          strokeOpacity="0.08"
          strokeWidth="1"
        />
        <ellipse
          cx="720"
          cy="470"
          rx="960"
          ry="575"
          stroke="#ffffff"
          strokeOpacity="0.05"
          strokeWidth="1"
        />

        {/* Subtle axis & node markers */}
        <line
          x1="0"
          y1="470"
          x2="1440"
          y2="470"
          stroke="#ffffff"
          strokeOpacity="0.035"
          strokeWidth="1"
        />
        <line
          x1="720"
          y1="0"
          x2="720"
          y2="900"
          stroke="#ffffff"
          strokeOpacity="0.035"
          strokeWidth="1"
        />
        <circle cx="300" cy="470" r="2.5" fill="#10b981" fillOpacity="0.45" />
        <circle cx="1140" cy="470" r="2.5" fill="#10b981" fillOpacity="0.45" />
        <circle cx="450" cy="470" r="2" fill="#6366f1" fillOpacity="0.55" />
        <circle cx="990" cy="470" r="2" fill="#6366f1" fillOpacity="0.55" />
      </svg>

      {/* Top spacer / minimal header strip */}
      <div className="relative z-10 w-full px-6 sm:px-10 pt-7 flex items-center justify-between">
        <div className="inline-flex items-center gap-2.5">
          <div className="h-7 w-7 rounded-md bg-[#111114] border border-white/[0.08] flex items-center justify-center text-indigo-400">
            <ShieldCheck className="w-3.5 h-3.5" />
          </div>
          <span className="text-sm font-semibold tracking-tight text-zinc-100">
            BaseLineX
          </span>
        </div>

        {!authRequired && onExploreDemo && (
          <button
            type="button"
            onClick={onExploreDemo}
            className="text-xs font-mono text-zinc-400 hover:text-zinc-100 transition-colors inline-flex items-center gap-1"
          >
            <span>Open demo</span>
            <ArrowRight className="w-3 h-3" />
          </button>
        )}
      </div>

      {/* Centered Editorial Hero */}
      <main className="relative z-10 flex-1 flex flex-col items-center justify-center px-6 py-12 text-center max-w-3xl mx-auto">
        <div className="inline-flex items-center gap-2 rounded-full bg-[#111114]/90 border border-white/[0.08] px-3.5 py-1.5 mb-8">
          <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
          <span className="text-[11px] font-mono tracking-[0.16em] uppercase text-zinc-300">
            PARITY-VERIFIED MIGRATION
          </span>
        </div>

        <h1 className="tracking-tight font-bold text-5xl sm:text-6xl leading-[1.06] text-zinc-50">
          Your legacy code.
          <br />
          Proven parity.
        </h1>

        <p className="mt-6 text-sm sm:text-base text-zinc-300/80 max-w-xl leading-relaxed font-normal">
          Modernize legacy Python, JS, SQL, and enterprise codebases with
          line-cited proofs and automated behavioral parity checks.
        </p>

        <div className="mt-9 flex flex-wrap items-center justify-center gap-3">
          <button
            type="button"
            onClick={onSignIn}
            className="rounded-full px-6 py-2.5 text-sm font-medium text-zinc-100 bg-[#111114]/85 hover:bg-white/[0.06] border border-white/[0.15] hover:border-white/[0.3] transition-colors"
          >
            Sign in
          </button>

          <button
            type="button"
            onClick={allowSignup ? onCreateAccount : onSignIn}
            className="rounded-full px-6 py-2.5 text-sm font-medium bg-indigo-500 hover:bg-indigo-400 text-white transition-colors inline-flex items-center gap-1.5"
          >
            <span>{allowSignup ? "Create account" : "Access workspace"}</span>
            <ArrowRight className="w-3.5 h-3.5" />
          </button>
        </div>
      </main>

      {/* Bottom Proof Strip & Architectural Drawer Trigger */}
      <footer className="relative z-10 w-full px-6 sm:px-10 pb-7 pt-4 flex flex-col sm:flex-row items-center justify-between gap-4">
        <div className="flex items-center gap-3 self-start sm:self-auto">
          <button
            type="button"
            onClick={() => setDrawerOpen((prev) => !prev)}
            aria-expanded={drawerOpen}
            aria-label="Toggle BaseLineX architecture overview"
            className="h-9 w-9 rounded-full bg-[#111114]/90 hover:bg-[#111114] border border-white/[0.08] hover:border-white/[0.2] flex items-center justify-center text-zinc-400 hover:text-zinc-100 transition-colors"
          >
            {drawerOpen ? (
              <ChevronDown className="w-4 h-4" />
            ) : (
              <ChevronUp className="w-4 h-4" />
            )}
          </button>
        </div>

        <div className="flex flex-wrap items-center justify-center gap-3 text-[10px] sm:text-[11px] font-mono tracking-[0.14em] uppercase text-zinc-400">
          <span>ZERO-RETENTION SCRUBBING</span>
          <span className="h-1 w-1 rounded-full bg-emerald-500/80" />
          <span>EVERY LINE CITED</span>
          <span className="h-1 w-1 rounded-full bg-indigo-400/80" />
          <span>SIDE-BY-SIDE PARITY</span>
        </div>

        <div className="hidden sm:block w-9" aria-hidden="true" />
      </footer>

      {/* Compact Architectural Overview Drawer */}
      {drawerOpen && (
        <div
          role="region"
          aria-label="BaseLineX architecture overview"
          className="fixed bottom-20 left-6 right-6 sm:right-auto sm:w-[460px] z-30 rounded-xl bg-[#111114] border border-white/[0.12] p-4 text-left"
        >
          <div className="flex items-center justify-between pb-2.5 mb-3 border-b border-white/[0.08]">
            <span className="text-xs font-mono uppercase tracking-[0.12em] text-zinc-300">
              Platform Architecture
            </span>
            <button
              type="button"
              onClick={() => setDrawerOpen(false)}
              aria-label="Close architecture overview"
              className="text-zinc-500 hover:text-zinc-200 transition-colors"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>

          <div className="flex flex-col gap-3 text-xs">
            <div className="flex items-start gap-2.5">
              <ShieldCheck className="w-4 h-4 text-emerald-400 shrink-0 mt-0.5" />
              <div>
                <p className="font-medium text-zinc-100">
                  Zero-Retention Security Gate
                </p>
                <p className="text-zinc-400 mt-0.5 leading-relaxed">
                  Ephemeral secret redaction scrubs credentials prior to model
                  calls and wipes keys before audit or telemetry writes.
                </p>
              </div>
            </div>

            <div className="flex items-start gap-2.5">
              <CheckCircle2 className="w-4 h-4 text-indigo-400 shrink-0 mt-0.5" />
              <div>
                <p className="font-medium text-zinc-100">
                  Deterministic Behavioral Parity
                </p>
                <p className="text-zinc-400 mt-0.5 leading-relaxed">
                  Dual-runtime execution harnesses fuzz Python, JS/TS, SQL,
                  Java 21, and .NET 8 outputs with self-healing line proofs.
                </p>
              </div>
            </div>

            <div className="flex items-start gap-2.5">
              <GitPullRequest className="w-4 h-4 text-zinc-300 shrink-0 mt-0.5" />
              <div>
                <p className="font-medium text-zinc-100">
                  GitHub PR Gates &amp; OSV Auto-Patching
                </p>
                <p className="text-zinc-400 mt-0.5 leading-relaxed">
                  Automated PR policy verification, OSV.dev advisory upgrades,
                  and sink remediation verified against parity suites.
                </p>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
