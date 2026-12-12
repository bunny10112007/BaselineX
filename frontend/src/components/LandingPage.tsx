import { useEffect, useState } from "react";
import { motion, useReducedMotion } from "framer-motion";
import { Activity, ArrowRight, Braces, Check, ChevronRight, Code2, FileCode2, FolderOpen, GitBranch, GitPullRequest, Play, ScanLine, ShieldCheck, Terminal } from "lucide-react";
import "./landing.css";

// Adapted from ColorlibHQ/velora-ui's SaaS template and BlurFade (MIT).
interface LandingPageProps {
  allowSignup: boolean;
  authRequired: boolean;
  onSignIn: () => void;
  onCreateAccount: () => void;
  onExploreDemo?: () => void;
}

const steps = ["Read source", "Compare rewrite", "Verify outputs"];
// Keep these two fixed sample functions in sync with the displayed patch.
function legacyDiscount(total: number) {
  var rate = 0.1;
  return total * rate;
}
function rewrittenDiscount(total: number) {
  const rate = 0.1;
  return total * rate;
}
const samples = [0, 25, 100].map(input => ({
  original: legacyDiscount(input),
  rewritten: rewrittenDiscount(input),
}));
const outputsMatch = samples.every(sample => sample.original === sample.rewritten);
const cards = [
  { icon: ScanLine, title: "Map the repository", copy: "Import a ZIP or GitHub repository to see how modules depend on one another." },
  { icon: ShieldCheck, title: "Verify behavior", copy: "Compare the original and rewritten outputs, inspect mismatches, and review the retry." },
  { icon: GitPullRequest, title: "Review the patch", copy: "Take the diff, test evidence, and line citations into a pull request." },
];

function SampleWorkbench() {
  const reduced = useReducedMotion();
  const [phase, setPhase] = useState(-1);
  const running = phase >= 0 && phase < 2;
  useEffect(() => {
    if (!running) return;
    const timer = window.setTimeout(() => setPhase(phase + 1), reduced ? 0 : 800);
    return () => window.clearTimeout(timer);
  }, [phase, running, reduced]);

  return <section id="sample" className="lp-window" aria-label="Interactive modernization sample">
    <header className="lp-toolbar">
      <div className="flex items-center gap-3"><Terminal size={17} className="text-orange-300" /> Sample workbench</div>
      <span className="flex items-center gap-2 text-xs text-stone-400"><GitBranch size={13}/> main</span>
    </header>
    <div className="lp-editor">
      <aside className="lp-tree">
        <span className="lp-label">Explorer</span>
        <p className="mt-5 flex items-center gap-2"><FolderOpen size={15}/> billing</p>
        <p className="lp-selected"><FileCode2 size={14}/> discounts.js</p>
      </aside>
      <div className="lp-source">
        <p className="lp-label mb-4">discounts.js <span aria-hidden="true"> / </span> {phase < 1 ? "Source" : "Patch"}</p>
        <pre><code><span className="text-violet-300">function</span> discount(total) {"{"}{"\n"}{phase >= 1 && <span className="lp-remove">− </span>}<span className="text-orange-200">  var</span> rate = 0.1;{"\n"}{phase >= 1 && <span className="lp-add">+   const rate = 0.1;{"\n"}</span>}  <span className="text-violet-300">return</span> total * rate;{"\n"}{"}"}</code></pre>
      </div>
    </div>
    <footer className="lp-runbar">
      <span role="status" className="inline-flex items-center gap-2">{phase === 2 ? <Check size={15} className="text-emerald-300"/> : <Activity size={15}/>}
        {phase === 2 ? (outputsMatch ? samples.map(sample => sample.rewritten).join(" · ") + " — 3 sample outputs match" : "Sample outputs differ") : phase < 0 ? "Ready to compare three inputs" : steps[phase]}
      </span>
      <button disabled={running} onClick={() => setPhase(reduced ? 2 : 0)}><Play size={13}/>{running ? "Running…" : phase === 2 ? "Replay sample" : "Run sample"}</button>
    </footer>
  </section>;
}

export function LandingPage({allowSignup, authRequired, onSignIn, onCreateAccount, onExploreDemo}: LandingPageProps) {
  const reduced = useReducedMotion();
  return <div className="lp-page">
    <header className="lp-nav">
      <a href="#landing-top" className="lp-brand"><span><Code2 size={19}/></span>BaseLineX</a>
      <nav aria-label="Landing page navigation"><button type="button" onClick={!authRequired && onExploreDemo ? onExploreDemo : onSignIn}>Workbench</button><a href="#architecture">Architecture</a></nav>
      <button className="lp-sign" onClick={onSignIn}>Sign in <ArrowRight size={15}/></button>
    </header>
    <main id="landing-top">
      <section className="lp-hero">
        <div className="lp-glow" aria-hidden="true"/>
        <div className="relative mx-auto text-center">
          <p className="lp-kicker"><GitBranch size={13}/> Legacy modernization</p>
          <h1>Modernize the code.<br/><em>Prove the behavior.</em></h1>
          <p className="lp-lead">Turn legacy modules into reviewable patches. Run both versions side by side and see exactly what changed.</p>
          <div className="lp-actions">
            <button onClick={allowSignup ? onCreateAccount : onSignIn}>{allowSignup ? "Create account" : "Access workspace"} <ArrowRight size={16}/></button>
            {!authRequired && onExploreDemo ? <button onClick={onExploreDemo}>Explore demo <ChevronRight size={15}/></button> : <a href="#sample">Try the sample <ChevronRight size={15}/></a>}
          </div>
        </div>
        <motion.div className="lp-preview" initial={reduced ? false : {opacity:0,y:16,filter:"blur(4px)"}} animate={{opacity:1,y:0,filter:"blur(0px)"}} transition={{duration:reduced ? 0 : 0.55}}>
          <SampleWorkbench/>
        </motion.div>
      </section>
      <section id="architecture" className="lp-architecture">
        <h2>Inside the workbench</h2>
        <div className="lp-cards">{cards.map(({icon:Icon,title,copy}) => <article key={title}><Icon size={21}/><h3>{title}</h3><p>{copy}</p></article>)}</div>
        <p className="lp-languages"><Braces size={15}/> Python · JavaScript / TypeScript · SQL · Java · .NET</p>
      </section>
    </main>
  </div>;
}
