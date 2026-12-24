import { useEffect, useState } from "react";

export type Rgb = [number, number, number];

export interface Palette {
  main: Rgb;
  second: Rgb;
  warning: Rgb; // Must stand apart from `main`
}

export const PALETTES = {
  Cyan: { main: [42, 186, 230], second: [255, 112, 30], warning: [255, 180, 84] },
  Blue: { main: [72, 136, 255], second: [176, 92, 255], warning: [255, 180, 84] },
  Ember: { main: [255, 128, 44], second: [255, 206, 84], warning: [255, 236, 130] },
  Ice: { main: [196, 222, 240], second: [92, 160, 220], warning: [255, 180, 84] },
} satisfies Record<string, Palette>;

export type PaletteName = keyof typeof PALETTES;
export const PALETTE_NAMES = Object.keys(PALETTES) as PaletteName[];

const STORAGE_KEY = "jarvis.palette";

function savedPalette(): PaletteName {
  const saved = localStorage.getItem(STORAGE_KEY);
  return PALETTE_NAMES.find((name) => name === saved) ?? "Cyan";
}

/** The chosen colors, remembered between starts and shared by the HUD and full screen. */
export function usePalette() {
  const [name, setName] = useState(savedPalette);

  useEffect(() => {
    // Fires only for changes made in the other window
    const onStorage = () => setName(savedPalette());
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  useEffect(() => {
    const { main, warning } = PALETTES[name];
    const root = document.documentElement.style;
    root.setProperty("--accent", `rgb(${main.join(" ")})`);
    root.setProperty("--warning", `rgb(${warning.join(" ")})`);
  }, [name]);

  const choose = (next: PaletteName) => {
    localStorage.setItem(STORAGE_KEY, next);
    setName(next);
  };
  return { name, choose };
}
