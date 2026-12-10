<script setup lang="ts">
defineProps<{ name: string; size?: number }>();
const paths: Record<string, string[]> = {
  home: ['M3 10 12 3l9 7v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V10Z', 'M9 21v-8h6v8'],
  activity: ['M3 12h4l3-8 4 16 3-8h4'],
  report: ['M14 2H5v20h14V7Z', 'M14 2v5h5M8 12h8m-8 4h8'],
  settings: ['m9 3-1 3-3 1-2 3 2 2-1 3 3 2 1 3h4l1-3 3-1 2-3-2-2 1-3-3-2-1-3H9Z', 'M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z'],
  menu: ['M4 6h16M4 12h16M4 18h16'],
  file: ['M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z', 'M14 2v6h6M8 13h8m-8 4h5'],
  upload: ['M12 16V3m-5 5 5-5 5 5', 'M4 15v5a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-5'],
  check: ['m5 12 4 4L19 6'],
  chat: ['M21 11.5a8.4 8.4 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.4 8.4 0 0 1-3.8-.9L3 21l1.9-5.7a8.4 8.4 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.4 8.4 0 0 1 3.8-.9h.5a8.5 8.5 0 0 1 8 8v.5Z', 'M8 10h8m-8 4h5'],
  spark: ['m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5L12 3Z', 'M20 2v4m-2-2h4'],
  info: ['M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z', 'M12 11v6m0-10h.01'],
  book: ['M12 5v16M3 3h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5v16h-5a4 4 0 0 0-4 2 4 4 0 0 0-4-2H3V3Z'],
  search: ['m21 21-4.4-4.4', 'M19 10.5a8.5 8.5 0 1 1-17 0 8.5 8.5 0 0 1 17 0Z'],
  graph: ['M9 5h6M6 8v8m12-8v8M9 19h6M8 7l8 10M8 17 16 7', 'M9 5a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM21 5a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM9 19a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM21 19a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z'],
  arrow: ['M4 12h16m-6-6 6 6-6 6'],
  send: ['m3 4 18 8-18 8 3-8-3-8Z', 'M6 12h15'],
  expand: ['M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5', 'M8 12h8m-4-4v8'],
  plus: ['M5 12h14m-7-7v14'], minus: ['M5 12h14'],
  reset: ['M3 11a9 9 0 1 1 2 7', 'M3 4v7h7'],
  chevron: ['m9 5 7 7-7 7'], chevrons: ['m5 5 7 7-7 7m7-14 7 7-7 7'], logout: ['M9 4H4v16h5m5-14 6 6-6 6m-6-6h12'],
  shield: ['m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6l8-3Z', 'm8 12 3 3 5-6'],
  link: ['m9 15 6-6', 'M8 17l-1 1a4 4 0 0 1-6-6l5-5a4 4 0 0 1 6 0m4 0 1-1a4 4 0 0 1 6 6l-5 5a4 4 0 0 1-6 0'],
  close: ['m6 6 12 12M6 18 18 6'],
  filter: ['M4 6h16M7 12h10m-7 6h4'],
  eye: ['M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12Z', 'M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z'],
};
</script>
<template>
  <svg :width="size ?? 18" :height="size ?? 18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path v-for="(path, index) in paths[name] || paths.graph" :key="index" :d="path" /></svg>
</template>
