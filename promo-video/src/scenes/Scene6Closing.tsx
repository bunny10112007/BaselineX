import React from "react";
import { Code2, ShieldCheck, Terminal } from "lucide-react";
import { interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { EditorialCaption } from "../components/EditorialCaption";
import { KineticHeadline } from "../components/KineticHeadline";

export const Scene6Closing: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const logoSpring = spring({
    frame: Math.max(0, frame - 42),
    fps,
    config: { damping: 14, stiffness: 145 },
  });

  const pillSpring = spring({
    frame: Math.max(0, frame - 66),
    fps,
    config: { damping: 16, stiffness: 150 },
  });

  // Subtle radiating pulse rings around logo
  const ring1 = (frame % 48) / 48;
  const ring2 = ((frame + 24) % 48) / 48;

  return (
    <div
      style={{
        position: "absolute",
        inset: 0,
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        gap: 44,
        paddingBottom: 42,
      }}
    >
      <KineticHeadline
        words={[
          { text: "Source-line" },
          { text: "traceability." },
          { text: "Zero" },
          { text: "silent" },
          { text: "regressions.", highlight: "yellow" },
        ]}
        startFrame={0}
        framesPerWord={6}
        fontSize={56}
        maxWidth={1360}
      />

      {/* Centered Logo Lockup with Radiating Pulse Rings */}
      <div
        style={{
          position: "relative",
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          gap: 24,
          marginTop: 10,
          opacity: logoSpring,
          transform: `scale(${interpolate(logoSpring, [0, 1], [0.88, 1])})`,
        }}
      >
        <div
          style={{
            position: "relative",
            display: "flex",
            alignItems: "center",
            gap: 20,
          }}
        >
          {/* Pulse Ring 1 */}
          <div
            style={{
              position: "absolute",
              left: 44,
              top: 44,
              width: 90,
              height: 90,
              marginLeft: -45,
              marginTop: -45,
              borderRadius: 28,
              border: "2px solid rgba(250, 204, 21, 0.55)",
              transform: `scale(${1 + ring1 * 1.1})`,
              opacity: (1 - ring1) * 0.75,
              pointerEvents: "none",
            }}
          />
          {/* Pulse Ring 2 */}
          <div
            style={{
              position: "absolute",
              left: 44,
              top: 44,
              width: 90,
              height: 90,
              marginLeft: -45,
              marginTop: -45,
              borderRadius: 28,
              border: "2px solid rgba(99, 102, 241, 0.45)",
              transform: `scale(${1 + ring2 * 1.1})`,
              opacity: (1 - ring2) * 0.65,
              pointerEvents: "none",
            }}
          />

          <div
            style={{
              width: 88,
              height: 88,
              borderRadius: 22,
              backgroundColor: "#111318",
              boxShadow: "0 22px 50px rgba(17, 19, 24, 0.22)",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              position: "relative",
            }}
          >
            <ShieldCheck size={44} color="#FACC15" strokeWidth={2} />
            <div
              style={{
                position: "absolute",
                bottom: -7,
                right: -7,
                width: 32,
                height: 32,
                borderRadius: 9,
                backgroundColor: "#6366F1",
                border: "3px solid #FAFAF8",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
              }}
            >
              <Code2 size={16} color="#FFFFFF" strokeWidth={2.4} />
            </div>
          </div>

          <span
            style={{
              fontSize: 80,
              fontWeight: 800,
              letterSpacing: "-0.045em",
              color: "#111318",
              lineHeight: 1,
            }}
          >
            BaseLine<span style={{ color: "#6366F1" }}>X</span>
          </span>
        </div>

        {/* Command Pill */}
        <div
          className="font-mono"
          style={{
            opacity: pillSpring,
            transform: `translateY(${interpolate(pillSpring, [0, 1], [14, 0])}px)`,
            backgroundColor: "#111318",
            color: "#FAFAF8",
            borderRadius: 999,
            padding: "13px 30px",
            boxShadow: "0 16px 38px rgba(17, 19, 24, 0.16)",
            display: "inline-flex",
            alignItems: "center",
            gap: 12,
            fontSize: 19,
            fontWeight: 700,
          }}
        >
          <Terminal size={19} color="#FACC15" />
          <span>Code Red &apos;26 · Track 1 · PS 01</span>
        </div>
      </div>

      <EditorialCaption
        text="BaseLineX — built for Code Red 26."
        accentWord="BaseLineX"
        delayFrames={16}
      />
    </div>
  );
};
