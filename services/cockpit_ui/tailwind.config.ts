import type { Config } from "tailwindcss";

// OptionsR cockpit — Nexus dark-mode palette (per design-foundations)
const config: Config = {
  content: [
    "./pages/**/*.{js,ts,jsx,tsx,mdx}",
    "./components/**/*.{js,ts,jsx,tsx,mdx}",
    "./app/**/*.{js,ts,jsx,tsx,mdx}",
    "./lib/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  theme: {
    extend: {
      colors: {
        // Nexus dark-mode roles (from design-foundations skill)
        background: "#171614",
        surface: "#1C1B19",
        "surface-alt": "#201F1D",
        border: "#393836",
        text: "#CDCCCA",
        "text-muted": "#797876",
        "text-faint": "#5A5957",
        primary: "#4F98A3",
        "primary-hover": "#227F8B",
        error: "#D163A7",
        warning: "#BB653B",
        success: "#6DAA45",
      },
      fontFamily: {
        sans: ["var(--font-inter)", "system-ui", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "Monaco", "monospace"],
      },
      fontSize: {
        // 16px body floor enforced
        xs: ["12px", { lineHeight: "16px" }],
        sm: ["14px", { lineHeight: "20px" }],
        base: ["16px", { lineHeight: "24px" }],
        lg: ["18px", { lineHeight: "28px" }],
        xl: ["20px", { lineHeight: "28px" }],
        "2xl": ["24px", { lineHeight: "32px" }],
        "3xl": ["32px", { lineHeight: "40px" }],
      },
    },
  },
  plugins: [],
};
export default config;
