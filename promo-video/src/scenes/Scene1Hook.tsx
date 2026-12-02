import React from "react";
import { AlertTriangle, Code2, FileCode2, FileDiff, ShieldCheck, Sparkles } from "lucide-react";
import { interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { EditorialCaption } from "../components/EditorialCaption";
import { KineticHeadline } from "../components/KineticHeadline";

export const Scene1Hook: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  // Phase A (0-130): Typing hook + floating mini cards
  // Phase B (130-240): Morph into BaseLineX emblem + Verified AI Legacy Modernization pill
  const phaseAOpacity = interpolate(frame, [118, 134], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const phaseAScale = interpolate(frame, [118, 134], [1, 0.94], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  const phaseBSpring = spring({
    frame: Math.max(0, frame - 128),
    fps,
    config: { damping: 14, stiffness: 150 },
  });

  const sceneFadeOut = interpolate(frame, [228, 240], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  const floatCards = [
    {
      title: "legacy_payroll_calc.py",
      meta: "25 lines · Untyped Python",
      icon: FileCode2,
      iconColor: "#6366F1",
      x: 185,
      y: 165,
      delay: 12,
      bobSpeed: 16,
    },
    {
      title: "SyntaxWarning",
      meta: "Mutable default deductions=[]",
      icon: AlertTriangle,
      iconColor: "#D97706",
      x: 1410,
      y: 185,
      delay: 24,
      bobSpeed: 19,
    },
    {
      title: "Diff +412 -389",
      meta: "No executable parity proof",
      icon: FileDiff,
      iconColor: "#E11D48",
      x: 1360,
      y: 725,
      delay: 36,
      bobSpeed: 14,
    },
  ];

  return (
    <div
      style={{
        position: "absolute",
        inset: 0,
        opacity: sceneFadeOut,
      }}
    >
      {/* PHASE A: Kinetic Hook + Floating Mini Cards */}
      <div
        style={{
          position: "absolute",
          inset: 0,
          opacity: phaseAOpacity,
          transform: `scale(${phaseAScale})`,
          pointerEvents: "none",
        }}
      >
        {floatCards.map((card) => {
          const cardPop = spring({
            frame: Math.max(0, frame - card.delay),
            fps,
            config: { damping: 16, stiffness: 160 },
          });
          const bobY = Math.sin(frame / card.bobSpeed) * 7;
          const Icon = card.icon;

          return (
            <div
              key={card.title}
              style={{
                position: "absolute",
                left: card.x,
                top: card.y + bobY,
                opacity: cardPop,
                transform: `scale(${interpolate(cardPop, [0, 1], [0.85, 1])})`,
                backgroundColor: "rgba(255, 255, 255, 0.94)",
                border: "1px solid rgba(17, 19, 24, 0.08)",
                borderRadius: 16,
                padding: "14px 20px",
                boxShadow: "0 18px 42px rgba(17, 19, 24, 0.08)",
                display: "flex",
                alignItems: "center",
                gap: 12,
              }}
            >
              <div
                style={{
                  width: 38,
                  height: 38,
                  borderRadius: 10,
                  backgroundColor: "#FAFAF8",
                  border: "1px solid rgba(17, 19, 24, 0.08)",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                }}
              >
                <Icon size={20} color={card.iconColor} />
              </div>
              <div>
                <div className="font-mono" style={{ fontSize: 15, fontWeight: 700, color: "#111318" }}>
                  {card.title}
                </div>
                <div style={{ fontSize: 13, color: "#52525B" }}>{card.meta}</div>
              </div>
            </div>
          );
        })}

        <div
          style={{
            height: "100%",
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            justifyContent: "center",
            padding: "0 160px",
          }}
        >
          <KineticHeadline
            words={[
              { text: "Still" },
              { text: "refactoring" },
              { text: "legacy" },
              { text: "code" },
              { text: "manually?", highlight: "yellow" },
            ]}
            startFrame={4}
            framesPerWord={8}
            fontSize={76}
            maxWidth={1120}
          />
        </div>
      </div>

      {/* PHASE B: BaseLineX Emblem Lockup */}
      {frame >= 124 && (
        <div
          style={{
            position: "absolute",
            inset: 0,
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            justifyContent: "center",
            gap: 26,
            opacity: phaseBSpring,
            transform: `scale(${interpolate(phaseBSpring, [0, 1], [0.88, 1])})`,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 22 }}>
            <div
              style={{
                width: 96,
                height: 96,
                borderRadius: 24,
                backgroundColor: "#111318",
                boxShadow: "0 24px 54px rgba(17, 19, 24, 0.22)",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                position: "relative",
              }}
            >
              <ShieldCheck size={48} color="#FACC15" strokeWidth={2} />
              <div
                style={{
                  position: "absolute",
                  bottom: -8,
                  right: -8,
                  width: 36,
                  height: 36,
                  borderRadius: 10,
                  backgroundColor: "#6366F1",
                  border: "3px solid #FAFAF8",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                }}
              >
                <Code2 size={18} color="#FFFFFF" strokeWidth={2.4} />
              </div>
            </div>

            <div
              style={{
                fontSize: 88,
                fontWeight: 800,
                letterSpacing: "-0.045em",
                color: "#111318",
                lineHeight: 1,
              }}
            >
              BaseLine
              <span style={{ color: "#6366F1" }}>X</span>
            </div>
          </div>

          <div
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 10,
              backgroundColor: "#111318",
              color: "#FAFAF8",
              borderRadius: 999,
              padding: "12px 28px",
              boxShadow: "0 14px 34px rgba(17, 19, 24, 0.16)",
            }}
          >
            <Sparkles size={19} color="#FACC15" />
            <span style={{ fontSize: 22, fontWeight: 700, letterSpacing: "-0.01em" }}>
              Verified AI Legacy Modernization
            </span>
          </div>
        </div>
      )}

      <EditorialCaption
        text="Meet BaseLineX — verified AI modernization with executable baseline proof."
        accentWord="BaseLineX"
        delayFrames={18}
      />
    </div>
  );
};
