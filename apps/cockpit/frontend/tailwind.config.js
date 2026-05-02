/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: "#0c0e10",
        panel: "#16191d",
        line: "#262a31",
        accent: "#6ee7b7",
        warn: "#fbbf24",
        crit: "#fb7185",
      },
      fontFamily: {
        mono: ["JetBrains Mono", "ui-monospace", "monospace"],
      },
    },
  },
  plugins: [],
};
