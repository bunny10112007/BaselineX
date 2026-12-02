import React from "react";
import { Check, CheckCircle2, FileDiff, Save, ShieldCheck, Sparkles } from "lucide-react";
import { interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { AnimatedCursor } from "../components/AnimatedCursor";
import { EditorialCaption } from "../components/EditorialCaption";
import { REVIEW_HUNKS } from "../data/demoData";

export const Scene5ReviewStatus: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  // Phase A (0-132): 6-card mini review grid + cursor clicking "Approve & Apply Patch" at frame 94
  // Phase B (126-240): Compact status card with sequential checkmarks -> morphing into "Modernized module ready"
  const phaseAOpacity = interpolate(frame, [120, 134], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  const clickedApply = frame >= 94;

  const statusCardSpring = spring({
    frame: Math.max(0, frame - 126),
    fps,
    config: { damping: 16, stiffness: 150 },
  });

  // Final pill morph at frame 190
  const showFinalPill = frame >= 188;
  const finalPillSpring = spring({
    frame: Math.max(0, frame - 188),
    fps,
    config: { damping: 14, stiffness: 165 },
  });

  const statusCardFade = interpolate(frame, [184, 194], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  const fadeOut = interpolate(frame, [228, 240], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  const checklist = [
    { label: "Baseline Parity: 100% Match", delay: 140 },
    { label: "Line Citations: 3/3 Verified", delay: 156 },
    { label: "Backup: .baselinex.bak", delay: 172 },
  ];

  return (
    <div style={{ position: "absolute", inset: 0, opacity: fadeOut }}>
      {/* PHASE A: 6-Card Mini Review Grid + Approve & Apply */}
      {frame < 138 && (
        <div
          style={{
            position: "absolute",
            inset: 0,
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            justifyContent: "center",
            gap: 26,
            padding: "0 120px 44px 120px",
            opacity: phaseAOpacity,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", width: "100%", maxWidth: 1420 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
              <div
                style={{
                  width: 40,
                  height: 40,
                  borderRadius: 12,
                  backgroundColor: "#111318",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                }}
              >
                <FileDiff size={20} color="#FACC15" />
              </div>
              <div>
                <div style={{ fontSize: 28, fontWeight: 800, color: "#111318", letterSpacing: "-0.025em" }}>
                  Smart Diff Review Grid
                </div>
                <div style={{ fontSize: 15, color: "#52525B" }}>
                  Every hunk verified against legacy_payroll_calc.py
                </div>
              </div>
            </div>

            <div
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 10,
                padding: "14px 26px",
                borderRadius: 14,
                backgroundColor: clickedApply ? "#10B981" : "#111318",
                color: "#FFFFFF",
                fontSize: 17,
                fontWeight: 700,
                boxShadow: clickedApply
                  ? "0 14px 36px rgba(16, 185, 129, 0.35)"
                  : "0 14px 32px rgba(17, 19, 24, 0.2)",
              }}
            >
              {clickedApply ? <CheckCircle2 size={19} /> : <Save size={19} color="#FACC15" />}
              <span>{clickedApply ? "Patch Applied (.baselinex.bak)" : "Approve & Apply Patch"}</span>
            </div>
          </div>

          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(3, 1fr)",
              gap: 18,
              width: "100%",
              maxWidth: 1420,
            }}
          >
            {REVIEW_HUNKS.map((hunk, idx) => {
              const cardPop = spring({
                frame: Math.max(0, frame - idx * 6),
                fps,
                config: { damping: 16, stiffness: 165 },
              });
              return (
                <div
                  key={hunk.span}
                  style={{
                    opacity: cardPop,
                    transform: `translateY(${interpolate(cardPop, [0, 1], [18, 0])}px)`,
                    backgroundColor: "rgba(255, 255, 255, 0.96)",
                    border: "1px solid rgba(17, 19, 24, 0.08)",
                    borderRadius: 16,
                    padding: "20px 22px",
                    boxShadow: "0 14px 36px rgba(17, 19, 24, 0.06)",
                    display: "flex",
                    flexDirection: "column",
                    gap: 10,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                    <span
                      className="font-mono"
                      style={{
                        fontSize: 12.5,
                        fontWeight: 700,
                        backgroundColor: "#FACC15",
                        color: "#111318",
                        padding: "2px 10px",
                        borderRadius: 999,
                      }}
                    >
                      {hunk.span}
                    </span>
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: 12.5, fontWeight: 700, color: "#059669" }}>
                      <Check size={14} strokeWidth={3} />
                      {hunk.status}
                    </span>
                  </div>
                  <div style={{ fontSize: 19, fontWeight: 800, color: "#111318", letterSpacing: "-0.015em" }}>
                    {hunk.title}
                  </div>
                  <div
                    className="font-mono"
                    style={{
                      fontSize: 12.5,
                      color: "#065F46",
                      backgroundColor: "#ECFDF5",
                      borderRadius: 8,
                      padding: "8px 10px",
                      whiteSpace: "nowrap",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                    }}
                  >
                    {hunk.diff}
                  </div>
                </div>
              );
            })}
          </div>

          <AnimatedCursor
            enterFrame={24}
            exitFrame={124}
            waypoints={[
              { frame: 24, x: 1120, y: 660 },
              { frame: 86, x: 1515, y: 315 }, // Approve & Apply Patch button
              { frame: 120, x: 1515, y: 315 },
            ]}
            clickFrames={[94]}
          />
        </div>
      )}

      {/* PHASE B: Compact Status Card -> Modernized Module Ready Pill */}
      {frame >= 124 && (
        <div
          style={{
            position: "absolute",
            inset: 0,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            paddingBottom: 42,
          }}
        >
          {!showFinalPill ? (
            <div
              style={{
                width: 640,
                backgroundColor: "rgba(255, 255, 255, 0.98)",
                border: "1px solid rgba(17, 19, 24, 0.09)",
                borderRadius: 22,
                padding: "34px 38px",
                boxShadow: "0 28px 70px rgba(17, 19, 24, 0.12)",
                opacity: statusCardSpring * statusCardFade,
                transform: `scale(${interpolate(statusCardSpring, [0, 1], [0.92, 1])})`,
                display: "flex",
                flexDirection: "column",
                gap: 18,
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 6 }}>
                <ShieldCheck size={24} color="#10B981" />
                <span style={{ fontSize: 22, fontWeight: 800, color: "#111318" }}>
                  Verification &amp; Backup Summary
                </span>
              </div>

              {checklist.map((item) => {
                const checkPop = spring({
                  frame: Math.max(0, frame - item.delay),
                  fps,
                  config: { damping: 14, stiffness: 180 },
                });
                return (
                  <div
                    key={item.label}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: 14,
                      padding: "14px 18px",
                      borderRadius: 14,
                      backgroundColor: "#FAFAF8",
                      border: "1px solid rgba(17, 19, 24, 0.07)",
                      opacity: checkPop,
                      transform: `translateX(${interpolate(checkPop, [0, 1], [-16, 0])}px)`,
                    }}
                  >
                    <div
                      style={{
                        width: 28,
                        height: 28,
                        borderRadius: "50%",
                        backgroundColor: "#10B981",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                      }}
                    >
                      <Check size={16} color="#FFFFFF" strokeWidth={3} />
                    </div>
                    <span className="font-mono" style={{ fontSize: 18, fontWeight: 700, color: "#111318" }}>
                      {item.label}
                    </span>
                  </div>
                );
              })}
            </div>
          ) : (
            <div
              style={{
                opacity: finalPillSpring,
                transform: `scale(${interpolate(finalPillSpring, [0, 1], [0.85, 1])})`,
                backgroundColor: "#111318",
                color: "#FAFAF8",
                borderRadius: 999,
                padding: "22px 44px",
                boxShadow: "0 24px 64px rgba(17, 19, 24, 0.24)",
                display: "inline-flex",
                alignItems: "center",
                gap: 16,
              }}
            >
              <div
                style={{
                  width: 38,
                  height: 38,
                  borderRadius: "50%",
                  backgroundColor: "#10B981",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                }}
              >
                <Sparkles size={20} color="#FFFFFF" />
              </div>
              <span style={{ fontSize: 34, fontWeight: 800, letterSpacing: "-0.025em" }}>
                Modernized module ready
              </span>
            </div>
          )}
        </div>
      )}

      <EditorialCaption
        text="Review the clean Smart Diff, approve with one click, and keep an automatic backup."
        accentWord="backup."
        delayFrames={8}
      />
    </div>
  );
};
