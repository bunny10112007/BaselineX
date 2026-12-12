/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      colors: {
        bx: {
          canvas: "rgb(var(--bx-canvas-rgb) / <alpha-value>)",
          panel: "rgb(var(--bx-panel-rgb) / <alpha-value>)",
          well: "rgb(var(--bx-well-rgb) / <alpha-value>)",
          ink: "var(--bx-ink)",
          soft: "var(--bx-soft)",
          muted: "var(--bx-muted)",
          subtle: "var(--bx-subtle)",
          "on-accent": "var(--bx-primary-ink)",
        },
        brand: {
          200: "#ffe0cc",
          300: "#ffd0b4",
          400: "rgb(var(--bx-accent-hover-rgb) / <alpha-value>)",
          500: "rgb(var(--bx-accent-rgb) / <alpha-value>)",
          600: "#ed9c72",
        },
      },
      borderRadius: { lg: "12px", xl: "16px" },
    },
  },
  plugins: [],
};
