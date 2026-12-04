# Pixel Pets asset packs

The bundled pets are from [Frakassets — Free Pets Pack](https://frakassets.itch.io/free-pets-pack)
and are licensed under [Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/);
see [LICENSE-ASSETS.md](LICENSE-ASSETS.md).
The HUD uses the original outlined, lit 32×32 sheets. Sleep uses the east-facing
`Sleep_East` row at 4 FPS with a sleep overlay. Running uses the front-facing
`Happy_South` row at 9 FPS with a 4-pixel hop. Error uses the sleep frames with a
flashing exclamation point.

| Pet id | Sprite | Default slot |
| --- | --- | --- |
| `cat` | Orange cat | Claude |
| `fox` | Red fox | Gemini |
| `hamster` | Golden hamster | Codex |
| `bunny` | White rabbit | Local |

A slot picks its pet with `pet = "<id>"` in `config.toml`. To add your own pack,
create a folder in the user pets folder (`pets/` next to `config.toml`, or
`AGENT_HUD_ASSETS_DIR`) and put `manifest.json` and the referenced PNGs in it.
The HUD looks for a slot's sprites in this order:

1. `<pets>/<agent>/`: a folder named after the agent (for example `codex`)
   overrides that slot's pet.
2. `<pets>/<pet id>/`: a user pack with the slot's pet id; this also lets you
   replace a bundled pet.
3. The bundled pack with that pet id.
4. The built-in drawn pet with that id (`cat`, `fox`, `hamster`, `bunny`), or
   the built-in fallback.

Use **Reload Sprites** in the HUD menu after editing or replacing a pack.

```json
{
  "sheet": "pet.png",
  "frame_width": 32,
  "frame_height": 32,
  "states": {
    "idle": {"row": 0, "frames": 4, "overlay": "zzz"},
    "running": {"file": "run.png", "row": 0, "start_col": 0, "fps": 10}
  }
}
```

- `frame_width` and `frame_height` give the size of one source frame in pixels.
  Every sheet in a pack uses the same dimensions.
- Each of `idle`, `running`, and `error` can specify a PNG `file` in the same
  folder. Otherwise it uses the top-level `sheet`. `row` and `start_col` are
  zero-based and default to `0`. Omit `frames` to use the remaining complete
  frames on that row.
- `fps` is a positive number. The defaults are 3 idle, 8 running, and 3 error
  frames per second. `overlay` can be `zzz` for alternating sleep marks or
  `error` for a flashing red exclamation point. If `error` is omitted and `idle`
  is available, the HUD uses the idle frames with the error overlay instead.
- PNG frames keep their aspect ratio and transparency inside a 40×40 icon.
  The HUD uses the largest integer scale that fits in device pixels and
  downscales only when a source frame is larger than the available space.
  Missing packs and states use the built-in sprites. An invalid pack produces a
  warning in the terminal and falls back to the built-in sprites for that slot.
