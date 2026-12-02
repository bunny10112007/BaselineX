import React from "react";
import { CheckCircle2, Cpu, ShieldCheck, Sparkles } from "lucide-react";
import { interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { AnimatedCursor } from "../components/AnimatedCursor";
import { EditorialCaption } from "../components/EditorialCaption";
import { KineticHeadline } from "../components/KineticHeadline";

export const Scene2SetupCard: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const cardSpring = spring({
    frame: Math.max(0, frame - 14),
    fps,
    config: { damping: 16, stiffness: 150 },
  });

  const fadeOut = interpolate(frame, [198, 210], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  // Cursor click timings (local frames):
  // 64: click [Python 3.12]
  // 116: click [Baseline Parity + AST]
  // 164: click [Modernize & Verify]
  const runtimeSelected = frame >= 64 ? "Python 3.12" : "Python 3.13";
  const modeSelected = frame >= 116 ? "Baseline Parity + AST" : "Syntax Only";
  const ctaClicked = frame >= 164;

  const ctaPulse = ctaClicked
    ? spring({
        frame: frame - 164,
        fps,
        config: { damping: 14, stiffness: 180 },
      })
    : 0;

  return (
    <div
      style={{
        position: "absolute",
        inset: 0,
        opacity: fadeOut,
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        gap: 34,
        paddingBottom: 42,
      }}
    >
      <KineticHeadline
        words={[
          { text: "It" },
          { text: "works" },
          { text: "right" },
          { text: "inside" },
          { text: "your" },
          { text: "workflow.", highlight: "yellow" },
        ]}
        startFrame={0}
        framesPerWord={5}
        fontSize={58}
      />

      {/* Floating Setup Card: "Two quick choices" */}
      <div
        style={{
          width: 780,
          backgroundColor: "rgba(255, 255, 255, 0.95)",
          borderRadius: 20,
          border: "1px solid rgba(17, 19, 24, 0.09)",
          boxShadow: "0 26px 64px rgba(17, 19, 24, 0.10), 0 2px 10px rgba(17, 19, 24, 0.04)",
          padding: "30px 34px",
          opacity: cardSpring,
          transform: `translateY(${interpolate(cardSpring, [0, 1], [28, 0])}px)`,
          display: "flex",
          flexDirection: "column",
          gap: 24,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <div
              style={{
                width: 34,
                height: 34,
                borderRadius: 10,
                backgroundColor: "#FACC15",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
              }}
            >
              <Cpu size={18} color="#111318" />
            </div>
            <span style={{ fontSize: 22, fontWeight: 800, color: "#111318", letterSpacing: "-0.02em" }}>
              Two quick choices
            </span>
          </div>
          <span
            className="font-mono"
            style={{
              fontSize: 13,
              fontWeight: 600,
              color: "#52525B",
              backgroundColor: "#F4F4F0",
              borderRadius: 8,
              padding: "4px 12px",
            }}
          >
            legacy_payroll_calc.py
          </span>
        </div>

        {/* Choice 1: Target Runtime */}
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <span style={{ fontSize: 14, fontWeight: 700, color: "#52525B", textTransform: "uppercase", letterSpacing: "0.06em" }}>
            1. Target Runtime
          </span>
          <div style={{ display: "flex", gap: 12 }}>
            {["Python 3.12", "Python 3.13", "Node 22"].map((opt) => {
              const selected = runtimeSelected === opt;
              return (
                <div
                  key={opt}
                  style={{
                    flex: 1,
                    padding: "13px 16px",
                    borderRadius: 12,
                    backgroundColor: selected ? "#111318" : "#F5F5F2",
                    border: selected
                      ? "1.5px solid #111318"
                      : "1px solid rgba(17, 19, 24, 0.08)",
                    color: selected ? "#FAFAF8" : "#3F3F46",
                    fontSize: 17,
                    fontWeight: 700,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    gap: 8,
                    boxShadow: selected ? "0 10px 24px rgba(17, 19, 24, 0.16)" : "none",
                  }}
                >
                  {selected && <CheckCircle2 size={17} color="#FACC15" />}
                  <span>{opt}</span>
                </div>
              );
            })}
          </div>
        </div>

        {/* Choice 2: Verification Mode */}
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <span style={{ fontSize: 14, fontWeight: 700, color: "#52525B", textTransform: "uppercase", letterSpacing: "0.06em" }}>
            2. Verification Mode
          </span>
          <div style={{ display: "flex", gap: 12 }}>
            {["Baseline Parity + AST", "Syntax Only"].map((mode) => {
              const selected = modeSelected === mode;
              return (
                <div
                  key={mode}
                  style={{
                    flex: mode === "Baseline Parity + AST" ? 1.45 : 1,
                    padding: "13px 18px",
                    borderRadius: 12,
                    backgroundColor: selected ? "#111318" : "#F5F5F2",
                    border: selected
                      ? "1.5px solid #111318"
                      : "1px solid rgba(17, 19, 24, 0.08)",
                    color: selected ? "#FAFAF8" : "#3F3F46",
                    fontSize: 17,
                    fontWeight: 700,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    gap: 8,
                    boxShadow: selected ? "0 10px 24px rgba(17, 19, 24, 0.16)" : "none",
                  }}
                >
                  {selected && <ShieldCheck size={17} color="#FACC15" />}
                  <span>{mode}</span>
                </div>
              );
            })}
          </div>
        </div>

        {/* Action CTA */}
        <div
          style={{
            marginTop: 4,
            padding: "16px 24px",
            borderRadius: 14,
            backgroundColor: ctaClicked ? "#6366F1" : "#111318",
            color: "#FFFFFF",
            fontSize: 18,
            fontWeight: 700,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            gap: 10,
            transform: ctaClicked ? `scale(${1 + Math.sin(ctaPulse * Math.PI) * 0.025})` : "scale(1)",
            boxShadow: ctaClicked
              ? "0 14px 36px rgba(99, 102, 241, 0.35)"
              : "0 12px 30px rgba(17, 19, 24, 0.18)",
          }}
        >
          <Sparkles size={19} color={ctaClicked ? "#FACC15" : "#FACC15"} />
          <span>{ctaClicked ? "Starting AST Trace & Parity Sandbox..." : "Modernize & Verify Baseline"}</span>
        </div>
      </div>

      {/* Choreographed Pointer Cursor */}
      <AnimatedCursor
        enterFrame={22}
        exitFrame={198}
        waypoints={[
          { frame: 22, x: 1320, y: 780 },
          { frame: 58, x: 715, y: 505 }, // [Python 3.12]
          { frame: 72, x: 715, y: 505 },
          { frame: 110, x: 805, y: 618 }, // [Baseline Parity + AST]
          { frame: 124, x: 805, y: 618 },
          { frame: 158, x: 960, y: 724 }, // [Modernize & Verify Baseline]
          { frame: 192, x: 960, y: 724 },
        ]}
        clickFrames={[64, 116, 164]}
      />

      <EditorialCaption
        text="Paste your legacy module, pick your target runtime, and hit modernize."
        accentWord="modernize."
        delayFrames={10}
      />
    </div>
  );
};
