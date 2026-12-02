import React from "react";
import { AlertTriangle, CheckCircle2, FileCode2, ScanLine } from "lucide-react";
import { interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { EditorialCaption } from "../components/EditorialCaption";
import { KineticHeadline } from "../components/KineticHeadline";
import { LEGACY_FILE_NAME, LEGACY_LINES, PIPELINE_CHAPTERS } from "../data/demoData";

export const Scene3ScanPipeline: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  // Phase A (0-108): Document scan card with sweeping line & pattern flags
  // Phase B (105-210): 5-Stage horizontal progress bar
  const scanCardOpacity = interpolate(frame, [96, 112], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const scanLinePct = interpolate(frame, [10, 88], [0, 100], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  const flag1Spring = spring({
    frame: Math.max(0, frame - 32),
    fps,
    config: { damping: 15, stiffness: 170 },
  });
  const flag2Spring = spring({
    frame: Math.max(0, frame - 58),
    fps,
    config: { damping: 15, stiffness: 170 },
  });

  const pipelineSpring = spring({
    frame: Math.max(0, frame - 104),
    fps,
    config: { damping: 16, stiffness: 150 },
  });

  const activeStage = interpolate(frame, [114, 194], [0, 4.9], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  const fadeOut = interpolate(frame, [198, 210], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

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
        gap: 36,
        paddingBottom: 42,
      }}
    >
      <KineticHeadline
        words={[
          { text: "BaseLineX" },
          { text: "reads" },
          { text: "your" },
          { text: "code" },
          { text: "and" },
          { text: "maps" },
          { text: "every" },
          { text: "line.", highlight: "yellow" },
        ]}
        startFrame={0}
        framesPerWord={4}
        fontSize={54}
        maxWidth={1380}
      />

      <div style={{ position: "relative", width: 1500, height: 430, display: "flex", alignItems: "center", justifyContent: "center" }}>
        {/* PHASE A: Document Scan Card */}
        {frame < 115 && (
          <div
            style={{
              position: "absolute",
              width: 960,
              backgroundColor: "rgba(255, 255, 255, 0.96)",
              borderRadius: 20,
              border: "1px solid rgba(17, 19, 24, 0.09)",
              boxShadow: "0 24px 60px rgba(17, 19, 24, 0.10)",
              padding: "22px 26px",
              opacity: scanCardOpacity,
              transform: `scale(${interpolate(scanCardOpacity, [0, 1], [0.95, 1])})`,
              overflow: "hidden",
            }}
          >
            {/* Card Header */}
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 14 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <FileCode2 size={20} color="#6366F1" />
                <span className="font-mono" style={{ fontSize: 16, fontWeight: 700, color: "#111318" }}>
                  {LEGACY_FILE_NAME}
                </span>
                <span
                  style={{
                    fontSize: 13,
                    fontWeight: 600,
                    color: "#52525B",
                    backgroundColor: "#F4F4F0",
                    padding: "3px 10px",
                    borderRadius: 999,
                  }}
                >
                  {LEGACY_LINES.length} lines
                </span>
              </div>
              <div style={{ display: "inline-flex", alignItems: "center", gap: 6, color: "#6366F1", fontSize: 14, fontWeight: 700 }}>
                <ScanLine size={16} />
                <span>AST + Line Scan</span>
              </div>
            </div>

            {/* Code Lines Preview with Scan Beam */}
            <div
              className="font-mono"
              style={{
                position: "relative",
                backgroundColor: "#F6F6F3",
                borderRadius: 12,
                border: "1px solid rgba(17, 19, 24, 0.07)",
                padding: "14px 16px",
                fontSize: 13.5,
                lineHeight: 1.65,
                color: "#3F3F46",
                overflow: "hidden",
              }}
            >
              {LEGACY_LINES.slice(0, 16).map((line, i) => {
                const ln = i + 1;
                const flagged = (ln === 6 && frame >= 32) || (ln === 14 && frame >= 58);
                return (
                  <div
                    key={ln}
                    style={{
                      display: "flex",
                      gap: 14,
                      padding: "0 8px",
                      borderRadius: 6,
                      backgroundColor: flagged ? "rgba(250, 204, 21, 0.38)" : "transparent",
                      color: flagged ? "#111318" : "#52525B",
                      fontWeight: flagged ? 700 : 400,
                    }}
                  >
                    <span style={{ color: "#A1A1AA", width: 46 }}>L{String(ln).padStart(4, "0")}</span>
                    <span style={{ whiteSpace: "pre" }}>{line || " "}</span>
                  </div>
                );
              })}

              {/* Sweeping Scan Beam */}
              <div
                style={{
                  position: "absolute",
                  left: 0,
                  right: 0,
                  top: `${scanLinePct}%`,
                  height: 3,
                  background: "linear-gradient(90deg, transparent, #6366F1 35%, #FACC15 65%, transparent)",
                  boxShadow: "0 0 18px rgba(99, 102, 241, 0.5)",
                }}
              />
            </div>

            {/* Floating Diagnostic Flags */}
            <div
              style={{
                position: "absolute",
                right: 28,
                top: 96,
                opacity: flag1Spring,
                transform: `translateX(${interpolate(flag1Spring, [0, 1], [20, 0])}px)`,
                backgroundColor: "#111318",
                color: "#FAFAF8",
                borderRadius: 12,
                padding: "10px 16px",
                boxShadow: "0 14px 32px rgba(17, 19, 24, 0.22)",
                display: "flex",
                alignItems: "center",
                gap: 8,
                fontSize: 14,
                fontWeight: 700,
              }}
            >
              <AlertTriangle size={16} color="#FACC15" />
              <span>Mutable Default Flagged at L0006</span>
            </div>

            <div
              style={{
                position: "absolute",
                right: 28,
                top: 235,
                opacity: flag2Spring,
                transform: `translateX(${interpolate(flag2Spring, [0, 1], [20, 0])}px)`,
                backgroundColor: "#111318",
                color: "#FAFAF8",
                borderRadius: 12,
                padding: "10px 16px",
                boxShadow: "0 14px 32px rgba(17, 19, 24, 0.22)",
                display: "flex",
                alignItems: "center",
                gap: 8,
                fontSize: 14,
                fontWeight: 700,
              }}
            >
              <AlertTriangle size={16} color="#FACC15" />
              <span>Integer Division at L0014</span>
            </div>
          </div>
        )}

        {/* PHASE B: Horizontal 5-Chapter Pipeline Strip */}
        {frame >= 102 && (
          <div
            style={{
              width: "100%",
              backgroundColor: "rgba(255, 255, 255, 0.96)",
              borderRadius: 22,
              border: "1px solid rgba(17, 19, 24, 0.09)",
              boxShadow: "0 24px 60px rgba(17, 19, 24, 0.09)",
              padding: "42px 36px",
              opacity: pipelineSpring,
              transform: `scale(${interpolate(pipelineSpring, [0, 1], [0.94, 1])})`,
              display: "flex",
              flexDirection: "column",
              gap: 28,
            }}
          >
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
              <span style={{ fontSize: 20, fontWeight: 800, color: "#111318", letterSpacing: "-0.02em" }}>
                5-Stage Verified Migration Pipeline
              </span>
              <span
                className="font-mono"
                style={{
                  fontSize: 13,
                  fontWeight: 700,
                  backgroundColor: "#FACC15",
                  color: "#111318",
                  padding: "4px 12px",
                  borderRadius: 999,
                }}
              >
                STAGE {Math.min(5, Math.floor(activeStage) + 1)} / 5
              </span>
            </div>

            <div style={{ display: "grid", gridTemplateColumns: "repeat(5, 1fr)", gap: 16 }}>
              {PIPELINE_CHAPTERS.map((step, idx) => {
                const completed = activeStage >= idx + 0.6;
                const current = Math.floor(activeStage) === idx;
                return (
                  <div
                    key={step.num}
                    style={{
                      backgroundColor: current
                        ? "#111318"
                        : completed
                        ? "#F5F5F2"
                        : "#FAFAF8",
                      border: current
                        ? "2px solid #111318"
                        : completed
                        ? "1.5px solid #10B981"
                        : "1px solid rgba(17, 19, 24, 0.09)",
                      borderRadius: 16,
                      padding: "22px 18px",
                      display: "flex",
                      flexDirection: "column",
                      gap: 14,
                      boxShadow: current ? "0 16px 36px rgba(17, 19, 24, 0.18)" : "none",
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                      <span
                        className="font-mono"
                        style={{
                          fontSize: 14,
                          fontWeight: 800,
                          color: current ? "#FACC15" : completed ? "#059669" : "#71717A",
                        }}
                      >
                        {step.num}
                      </span>
                      {completed ? (
                        <CheckCircle2 size={20} color="#10B981" />
                      ) : (
                        <div
                          style={{
                            width: 10,
                            height: 10,
                            borderRadius: "50%",
                            backgroundColor: current ? "#FACC15" : "#D4D4D8",
                          }}
                        />
                      )}
                    </div>
                    <div
                      style={{
                        fontSize: 20,
                        fontWeight: 800,
                        letterSpacing: "-0.02em",
                        color: current ? "#FAFAF8" : "#111318",
                      }}
                    >
                      {step.label}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>

      <EditorialCaption
        text="BaseLineX flags risky patterns and maps your migration in five clear stages."
        accentWord="five"
        delayFrames={10}
      />
    </div>
  );
};
