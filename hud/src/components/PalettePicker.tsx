import { PALETTE_NAMES, PaletteName, PALETTES } from "../palette";

export function PalettePicker({
  selected,
  onChoose,
}: {
  selected: PaletteName;
  onChoose: (name: PaletteName) => void;
}) {
  return (
    <div className="palette-picker" role="group" aria-label="Colors">
      {PALETTE_NAMES.map((name) => (
        <button
          key={name}
          type="button"
          className={`panel-btn ${name === selected ? "selected" : ""}`}
          aria-pressed={name === selected}
          onClick={() => onChoose(name)}
        >
          <span
            className="palette-dot"
            style={{
              background: `linear-gradient(90deg, rgb(${PALETTES[name].main}) 50%, rgb(${PALETTES[name].second}) 50%)`,
            }}
          />
          {name}
        </button>
      ))}
    </div>
  );
}
