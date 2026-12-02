import React from "react";
import {
  ArrowRight,
  CheckCircle2,
  Cloud,
  Code2,
  Cpu,
  FileCode2,
  MousePointerClick,
  ShieldCheck,
  Terminal,
} from "lucide-react";
import { Easing, interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { EditorialCaption } from "../components/EditorialCaption";
import {
  BASELINE_STDOUT,
  LEGACY_FILE_NAME,
  LEGACY_LINES,
  MODERNIZED_STDOUT,
} from "../data/demoData";

export const Scene4SplitPaneZoom: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  // Phase A (0-182): 1.25x Camera Zoom into Split-Pane UI
  // Phase B (182-270): Quick cut to 4-node Logic Flow Diagram
  const inPhaseA = frame < 182;

  const zoomScale = interpolate(frame, [0, 35, 110, 175], [0.98, 1.22, 1.22, 1.18], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: Easing.inOut(Easing.cubic),
  });

  // Pan subtly from left citation pane toward right parity stdout pane without clipping edges
  const panX = interpolate(frame, [0, 45, 95, 150], [40, 80, -80, -60], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: Easing.inOut(Easing.cubic),
  });
  const panY = interpolate(frame, [0, 45, 95, 150], [16, 28, -24, -14], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: Easing.inOut(Easing.cubic),
  });

  const parityLocked = frame >= 122;
  const paritySpring = spring({
    frame: Math.max(0, frame - 122),
    fps,
    config: { damping: 13, stiffness: 170 },
  });

  const flowSpring = spring({
    frame: Math.max(0, frame - 182),
    fps,
    config: { damping: 16, stiffness: 160 },
  });

  const flowNodes = [
    { label: "Legacy AST", sub: `Line-numbered L0001-L${String(LEGACY_LINES.length).padStart(4, "0")}`, icon: FileCode2, color: "#111318", bg: "#FACC15" },
    { label: "Gemini 4 Hydrogen", sub: "Typed Python 3.12 + citations", icon: Cpu, color: "#FFFFFF", bg: "#6366F1" },
    { label: "Isolated Parity Sandbox", sub: "Side-by-side stdout check", icon: Cloud, color: "#FFFFFF", bg: "#111318" },
    { label: "Verified Patch", sub: "100% Match · Ready to apply", icon: ShieldCheck, color: "#FFFFFF", bg: "#10B981" },
  ];

  const activeNode = interpolate(frame, [190, 255], [0, 3.8], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  const fadeOut = interpolate(frame, [258, 270], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <div style={{ position: "absolute", inset: 0, opacity: fadeOut }}>
      {inPhaseA ? (
        <div
          style={{
            position: "absolute",
            inset: 0,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            overflow: "hidden",
          }}
        >
          <div
            style={{
              width: 1340,
              backgroundColor: "rgba(255, 255, 255, 0.96)",
              borderRadius: 22,
              border: "1px solid rgba(17, 19, 24, 0.10)",
              boxShadow: "0 30px 80px rgba(17, 19, 24, 0.12)",
              padding: 20,
              transform: `translate(${panX}px, ${panY}px) scale(${zoomScale})`,
              transformOrigin: "center center",
              display: "flex",
              flexDirection: "column",
              gap: 14,
            }}
          >
            {/* Mock Split-Pane Toolbar */}
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                padding: "8px 14px",
                backgroundColor: "#F5F5F2",
                borderRadius: 12,
                border: "1px solid rgba(17, 19, 24, 0.07)",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <FileCode2 size={17} color="#6366F1" />
                <span className="font-mono" style={{ fontSize: 14, fontWeight: 700, color: "#111318" }}>
                  {LEGACY_FILE_NAME}
                </span>
                <span style={{ fontSize: 13, color: "#52525B" }}>Python 3.12 · Gemini 4 Hydrogen</span>
              </div>

              <div
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 7,
                  padding: "6px 14px",
                  borderRadius: 999,
                  backgroundColor: parityLocked ? "#10B981" : "#111318",
                  color: "#FFFFFF",
                  fontSize: 13,
                  fontWeight: 700,
                  transform: parityLocked
                    ? `scale(${interpolate(paritySpring, [0, 1], [0.85, 1])})`
                    : "scale(1)",
                }}
              >
                <CheckCircle2 size={15} />
                <span>{parityLocked ? "VERIFIED_PARITY · 100% Match" : "Running Parity Sandbox..."}</span>
              </div>
            </div>

            {/* Split Pane Body */}
            <div style={{ display: "grid", gridTemplateColumns: "1.02fr 0.98fr", gap: 16 }}>
              {/* Left Pane: L0006-L0016 Highlight + Citation Card */}
              <div
                style={{
                  backgroundColor: "#FAFAF8",
                  borderRadius: 14,
                  border: "1px solid rgba(17, 19, 24, 0.08)",
                  padding: 14,
                  display: "flex",
                  flexDirection: "column",
                  gap: 10,
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span style={{ fontSize: 13, fontWeight: 700, color: "#111318" }}>
                    Source-Line Inspector
                  </span>
                  <span className="font-mono" style={{ fontSize: 12, color: "#6366F1", fontWeight: 700 }}>
                    L0006–L0016
                  </span>
                </div>

                <div className="font-mono" style={{ fontSize: 12, lineHeight: 1.48 }}>
                  {LEGACY_LINES.slice(0, 17).map((line, i) => {
                    const ln = i + 1;
                    const highlighted = ln >= 6 && ln <= 16;
                    return (
                      <div
                        key={ln}
                        style={{
                          display: "flex",
                          gap: 10,
                          padding: "1px 6px",
                          borderRadius: 4,
                          backgroundColor: highlighted ? "rgba(250, 204, 21, 0.32)" : "transparent",
                          borderLeft: highlighted ? "3px solid #111318" : "3px solid transparent",
                          color: highlighted ? "#111318" : "#71717A",
                          fontWeight: highlighted ? 600 : 400,
                        }}
                      >
                        <span style={{ color: highlighted ? "#111318" : "#A1A1AA", width: 42 }}>
                          L{String(ln).padStart(4, "0")}
                        </span>
                        <span style={{ whiteSpace: "pre" }}>{line || " "}</span>
                      </div>
                    );
                  })}
                </div>

                {/* Clickable Citation Card */}
                <div
                  style={{
                    backgroundColor: "#111318",
                    color: "#FAFAF8",
                    borderRadius: 10,
                    padding: "10px 12px",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <MousePointerClick size={15} color="#FACC15" />
                    <span className="font-mono" style={{ fontSize: 12.5, fontWeight: 700, color: "#FACC15" }}>
                      {LEGACY_FILE_NAME}:L6-L16
                    </span>
                  </div>
                  <span style={{ fontSize: 11.5, color: "#D4D4D8" }}>Bounds Verified ({LEGACY_LINES.length} lines)</span>
                </div>
              </div>

              {/* Right Pane: Side-by-Side Execution Boxes */}
              <div
                style={{
                  backgroundColor: "#FAFAF8",
                  borderRadius: 14,
                  border: parityLocked
                    ? "1.5px solid #10B981"
                    : "1px solid rgba(17, 19, 24, 0.08)",
                  padding: 14,
                  display: "flex",
                  flexDirection: "column",
                  justifyContent: "space-between",
                  gap: 12,
                }}
              >
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
                    <Code2 size={16} color="#6366F1" />
                    <span style={{ fontSize: 13.5, fontWeight: 700, color: "#111318" }}>
                      Isolated Sandbox Parity Check
                    </span>
                  </div>
                  <span
                    className="font-mono"
                    style={{
                      fontSize: 11.5,
                      fontWeight: 700,
                      padding: "3px 9px",
                      borderRadius: 999,
                      backgroundColor: parityLocked ? "rgba(16,185,129,0.14)" : "#E4E4E7",
                      color: parityLocked ? "#047857" : "#52525B",
                    }}
                  >
                    {parityLocked ? "BYTE-IDENTICAL" : "EXECUTING"}
                  </span>
                </div>

                {/* Side-by-side stdout boxes */}
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                  <div
                    className="font-mono"
                    style={{
                      backgroundColor: "#FFFFFF",
                      border: "1px solid rgba(17, 19, 24, 0.09)",
                      borderRadius: 10,
                      padding: 12,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 5, fontSize: 11.5, fontWeight: 700, color: "#52525B", marginBottom: 8 }}>
                      <Terminal size={13} color="#6366F1" />
                      <span>Baseline Stdout: exit 0</span>
                    </div>
                    <div style={{ fontSize: 11.5, lineHeight: 1.6, color: "#111318" }}>
                      {BASELINE_STDOUT.map((r) => (
                        <div key={r}>{r}</div>
                      ))}
                    </div>
                  </div>

                  <div
                    className="font-mono"
                    style={{
                      backgroundColor: "#FFFFFF",
                      border: parityLocked
                        ? "1.5px solid #10B981"
                        : "1px solid rgba(17, 19, 24, 0.09)",
                      borderRadius: 10,
                      padding: 12,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 5, fontSize: 11.5, fontWeight: 700, color: "#047857", marginBottom: 8 }}>
                      <CheckCircle2 size={13} color="#10B981" />
                      <span>Modernized Stdout: exit 0</span>
                    </div>
                    <div style={{ fontSize: 11.5, lineHeight: 1.6, color: "#065F46", fontWeight: 600 }}>
                      {MODERNIZED_STDOUT.map((r) => (
                        <div key={r}>{r}</div>
                      ))}
                    </div>
                  </div>
                </div>

                {/* Parity Lock Banner */}
                <div
                  style={{
                    padding: "14px 16px",
                    borderRadius: 12,
                    backgroundColor: parityLocked ? "#ECFDF5" : "#F4F4F0",
                    border: parityLocked
                      ? "1.5px solid #10B981"
                      : "1px solid rgba(17, 19, 24, 0.08)",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <ShieldCheck size={18} color={parityLocked ? "#059669" : "#71717A"} />
                    <span style={{ fontSize: 13.5, fontWeight: 800, color: parityLocked ? "#065F46" : "#52525B" }}>
                      {parityLocked ? "VERIFIED_PARITY · 100% Match" : "Comparing outputs..."}
                    </span>
                  </div>
                  <span className="font-mono" style={{ fontSize: 12, color: "#047857", fontWeight: 700 }}>
                    0 regressions
                  </span>
                </div>
              </div>
            </div>
          </div>
        </div>
      ) : (
        /* PHASE B: 4-Node Horizontal Logic Flow Diagram */
        <div
          style={{
            position: "absolute",
            inset: 0,
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            justifyContent: "center",
            gap: 38,
            padding: "0 90px 40px 90px",
            opacity: flowSpring,
            transform: `scale(${interpolate(flowSpring, [0, 1], [0.95, 1])})`,
          }}
        >
          <div
            style={{
              backgroundColor: "#FACC15",
              color: "#111318",
              borderRadius: 999,
              padding: "6px 18px",
              fontSize: 14,
              fontWeight: 800,
              letterSpacing: "0.06em",
            }}
          >
            CLOSED-LOOP ARCHITECTURE
          </div>

          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              gap: 18,
              width: "100%",
              maxWidth: 1620,
            }}
          >
            {flowNodes.map((node, idx) => {
              const Icon = node.icon;
              const lit = activeNode >= idx;
              return (
                <React.Fragment key={node.label}>
                  <div
                    style={{
                      flex: 1,
                      backgroundColor: "rgba(255, 255, 255, 0.96)",
                      border: lit
                        ? "2px solid #111318"
                        : "1px solid rgba(17, 19, 24, 0.08)",
                      borderRadius: 20,
                      padding: "28px 22px",
                      boxShadow: lit
                        ? "0 22px 50px rgba(17, 19, 24, 0.12)"
                        : "0 12px 30px rgba(17, 19, 24, 0.05)",
                      display: "flex",
                      flexDirection: "column",
                      gap: 14,
                      transform: lit ? "translateY(-4px)" : "translateY(0)",
                    }}
                  >
                    <div
                      style={{
                        width: 48,
                        height: 48,
                        borderRadius: 14,
                        backgroundColor: node.bg,
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                      }}
                    >
                      <Icon size={24} color={node.color} />
                    </div>
                    <div style={{ fontSize: 22, fontWeight: 800, color: "#111318", letterSpacing: "-0.02em" }}>
                      {node.label}
                    </div>
                    <div style={{ fontSize: 15, color: "#52525B", lineHeight: 1.4 }}>{node.sub}</div>
                  </div>
                  {idx < flowNodes.length - 1 && (
                    <ArrowRight
                      size={28}
                      color={activeNode >= idx + 0.5 ? "#111318" : "#D4D4D8"}
                      strokeWidth={2.5}
                    />
                  )}
                </React.Fragment>
              );
            })}
          </div>
        </div>
      )}

      <EditorialCaption
        text="Side-by-side sandbox execution proves 100% output parity with exact line citations."
        accentWord="100%"
        delayFrames={8}
      />
    </div>
  );
};
