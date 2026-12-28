/** @type {import('tailwindcss').Config} */
export default {
  darkMode: 'class',
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        obsidian: {
          950: '#171827',
          900: '#202135',
          800: '#292b43',
          700: '#373952',
          600: '#50536b',
        },
        alabaster: {
          50: '#f9f8ff',
          100: '#f3f2fa',
          200: '#e8e6f2',
          300: '#d9d7e8',
        },
        jade: {
          50: '#f1eeff',
          100: '#e4dfff',
          400: '#a99aff',
          500: '#8171ee',
          600: '#6958dc',
          700: '#5847c5',
          800: '#44349e',
        },
        amberburn: {
          50: '#FFFBEB',
          100: '#FEF3C7',
          400: '#FBBF24',
          500: '#F59E0B',
          600: '#D97706',
          700: '#B45309',
        },
        crimson: {
          50: '#FFF1F2',
          500: '#F43F5E',
          600: '#E11D48',
          700: '#BE123C',
        },
      },
      fontFamily: {
        display: ['"Plus Jakarta Sans"', 'system-ui', 'sans-serif'],
        sans: ['Inter', 'system-ui', 'sans-serif'],
        mono: ['"JetBrains Mono"', 'ui-monospace', 'monospace'],
      },
      boxShadow: {
        editorial: '0 10px 30px -12px rgba(13, 27, 30, 0.12)',
        glowJade: '0 0 24px -4px rgba(16, 185, 129, 0.35)',
        glowAmber: '0 0 24px -4px rgba(245, 158, 11, 0.30)',
      },
    },
  },
  plugins: [],
};
