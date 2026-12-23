// Vanilla JS mount for @glass-hq/liquid-glass (v0.1.2) TabsMotion + Lens.
// Extracted directly from the official MIT-licensed package without React.
import {
  S as lerp,
  _ as Flex,
  f as isTouch,
  g as StretchFollower,
  i as shapeOf,
  l as resolveRecipe,
  o as materialPresets,
  p as bindPointer,
  s as blendRecipe,
  t as theEngine,
  u as ElementFlex,
  x as clamp01,
  y as Spring,
} from "./engine-zniq-GV3.js";

const SPRING_KNOB_UP = { size: [0.27, 0.625], impulse: 0.032 };
const SPRING_KNOB_DOWN = { size: [0.5, 0.7], impulse: 0.016 };
const SPRING_LENS = { size: [0.25, 1], impulse: 0 };
const MATERIAL_SPRINGS = {
  knob: { up: SPRING_KNOB_UP, down: SPRING_KNOB_DOWN },
  thumb: { up: SPRING_KNOB_UP, down: SPRING_KNOB_DOWN },
  lens: { up: SPRING_LENS, down: SPRING_LENS },
};
const GLASS_DOWN_SPRING = [0.4, 1];
const MIN_LIFT_HOLD = 0.22;
const DRAG_THRESHOLD = 4;
const LENS_GROW_RATIO = 16 / 62;
const TINTED_SCALE_BOOST = 0.16;

class LensMotion {
  surface;
  size = new Spring(0, [0.25, 1]);
  glass = new Spring(0, [0.25, 1]);
  #follower = new StretchFollower();
  #parts;
  #engine;
  #releasePill;
  #el = document.createElement("span");
  #center = { x: 0, y: 0 };
  #restSize = [0, 0];
  #liftedSize = [0, 0];
  #lifted = false;
  #heldFor = 0;
  #lastSizeKey = "";

  constructor(engine, parts) {
    this.#engine = engine;
    this.#parts = parts;
    this.#el.setAttribute("data-lg-lens", "");
    parts.control.append(this.#el);
    this.surface = engine.add(this.#el, {}, true);
    this.surface.look = (place) => this.#look(place.width, place.height);
    this.#releasePill = engine.drive(parts.pill);
    if (parts.material !== "lens") {
      engine.roles.set(parts.pill, { content: this.surface.id });
    }
  }

  get lifted() {
    return this.#lifted || this.glass.value > 0;
  }

  lift() {
    this.#lifted = true;
    this.#heldFor = 0;
    const { size, impulse } = MATERIAL_SPRINGS[this.#parts.material].up;
    this.size.to(1, size, impulse);
    this.glass.to(1, size, impulse);
  }

  lower() {
    this.#lifted = false;
  }

  place(center, restSize, liftedSize) {
    this.#center = center;
    this.#restSize = restSize;
    this.#liftedSize = liftedSize;
  }

  step(dt) {
    this.#heldFor += dt;
    if (!this.#lifted && this.size.target === 1 && this.#heldFor >= MIN_LIFT_HOLD) {
      const { size, impulse } = MATERIAL_SPRINGS[this.#parts.material].down;
      this.size.to(0, size, impulse);
      this.glass.to(0, GLASS_DOWN_SPRING);
    }
    const visible = this.glass.value > 0 || this.glass.target > 0;
    let moving = [this.size.step(dt), this.glass.step(dt, 0.002)].includes(true);
    if (visible) {
      if (this.#follower.step(dt)) moving = true;
      const [tw, th] = this.size.target === 1 ? this.#liftedSize : this.#restSize;
      const target = {
        x: this.#center.x + this.#follower.x.value,
        y: this.#center.y + this.#follower.y.value,
      };
      this.#follower.follow(target, tw, th, this.#lifted, dt);
    }
    this.#parts.control.toggleAttribute("data-lg-lifted", this.glass.value > 0.5);
    this.#paintPill();
    return moving || this.size.target === 1;
  }

  #box() {
    const t = this.size.value;
    const { scaleX, scaleY, x, y } = this.#follower;
    const width = lerp(this.#restSize[0], this.#liftedSize[0], t) * scaleX.value;
    const height = lerp(this.#restSize[1], this.#liftedSize[1], t) * scaleY.value;
    return {
      x: this.#center.x + x.value * scaleX.value - width / 2,
      y: this.#center.y + y.value * scaleY.value - height / 2,
      width,
      height,
    };
  }

  #paintPill() {
    const { pill } = this.#parts;
    const [rw, rh] = this.#restSize;
    const key = `${rw}px ${rh}px`;
    if (key !== this.#lastSizeKey) {
      this.#lastSizeKey = key;
      pill.style.width = `${rw}px`;
      pill.style.height = `${rh}px`;
      this.#engine.invalidate();
    }
    const b = this.#box();
    const sx = b.width / (rw || 1);
    const sy = b.height / (rh || 1);
    pill.style.transform =
      sx === 1 && sy === 1
        ? `translate(${b.x}px, ${b.y}px)`
        : `translate(${b.x}px, ${b.y}px) scale(${sx}, ${sy})`;
    pill.style.opacity = String(1 - clamp01(this.glass.value));
  }

  #look(width, height) {
    const amt = clamp01(this.glass.value);
    if (amt === 0) return null;
    const { margin = 32, material } = this.#parts;
    const b = this.#box();
    const side = Math.min(b.width, b.height);
    const recipe = resolveRecipe(material, {
      side,
      dark: this.surface.darkness > 0.5,
      pixelRatio: devicePixelRatio,
    });
    return {
      recipe: blendRecipe(materialPresets[material], recipe, amt),
      box: {
        x: -margin,
        y: -margin,
        width: width + 2 * margin,
        height: height + 2 * margin,
      },
      shapes: Float32Array.from(shapeOf(b, "capsule")),
    };
  }

  remove() {
    this.#releasePill();
    this.#engine.roles.delete(this.#parts.pill);
    this.#engine.remove(this.surface);
    this.#el.remove();
  }
}

class TabsMotion {
  #engine;
  #parts;
  #lens;
  #flex = new Flex();
  #elFlex;
  #x = new Spring(0, [0.4, 0.85]);
  #setGlow;
  #unbindPointer;
  #releases = [];
  #copies = [];
  #slots = [];
  #size = { width: 0, height: 0 };
  #selected = -1;
  #pressing = false;
  #dragging = false;
  #pendingLower = false;
  #lastScale = "";

  constructor(engine, setGlow, parts, onSelect) {
    this.#engine = engine;
    this.#setGlow = setGlow;
    this.#elFlex = new ElementFlex(parts.control);
    this.#parts = parts;
    this.#lens = new LensMotion(engine, {
      material: "lens",
      control: parts.control,
      pill: parts.pill,
    });
    engine.roles.set(parts.row, { except: this.#lens.surface.id });
    engine.roles.set(parts.tinted, {
      only: this.#lens.surface.id,
      content: this.#lens.surface.id,
    });
    this.#releases.push(engine.drive(parts.control));

    let grabOffset = 0;
    let startX = 0;
    let hoverIdx = 0;

    this.#unbindPointer = bindPointer(parts.control, {
      down: (pt, ev) => {
        hoverIdx = this.#slotAt(pt.x);
        grabOffset = pt.x - this.#centerOf(hoverIdx);
        startX = pt.x;
        this.#pressing = true;
        this.#dragging = false;
        this.#pendingLower = false;
        this.#lens.lift();
        this.#x.to(this.#centerOf(hoverIdx), [0.4, 0.85]);
        this.#flex.press(pt, this.#size.width, this.#size.height, isTouch(ev));
        this.#wake();
      },
      move: (pt) => {
        this.#flex.move(pt);
        if (Math.abs(pt.x - startX) >= DRAG_THRESHOLD) {
          this.#dragging = true;
        }
        if (this.#dragging) {
          const half = (this.#slots[hoverIdx]?.width ?? 0) / 2;
          this.#x.to(clamp01(pt.x - grabOffset, half, Math.max(half, this.#size.width - half)), [0.2, 0.85]);
          hoverIdx = this.#slotAt(pt.x);
        }
        this.#wake();
      },
      up: (_pt, canceled) => {
        this.#pressing = false;
        this.#flex.release();
        const chosen = canceled ? this.#selected : hoverIdx;
        const same = chosen === this.#selected;
        if (Math.abs(this.#x.value - this.#x.target) < 8) {
          this.#lens.lower();
        } else {
          this.#pendingLower = true;
        }
        this.#selected = chosen;
        this.#x.to(this.#centerOf(chosen), [0.4, 0.85]);
        if (!canceled && !(same && this.#dragging)) {
          onSelect(chosen);
        }
        this.#wake();
      },
    });
  }

  #slotAt(x) {
    const inside = (s) => x >= s.left && x < s.left + s.width;
    const cur = this.#slots[this.#selected];
    if (cur && inside(cur)) return this.#selected;
    let best = 0;
    for (let i = 0; i < this.#slots.length; i++) {
      if (Math.abs(this.#centerOf(i) - x) < Math.abs(this.#centerOf(best) - x)) {
        best = i;
      }
    }
    return best;
  }

  #centerOf(idx) {
    const s = this.#slots[idx];
    return s ? s.left + s.width / 2 : 0;
  }

  select(idx) {
    if (this.#pressing || idx === this.#selected || idx < 0) return;
    const first = this.#selected < 0;
    this.#selected = idx;
    this.#x.to(this.#centerOf(idx), [0.4, 0.85]);
    if (first) this.#x.jump(this.#x.target);
    this.#wake();
  }

  layout(items, copies) {
    const { control } = this.#parts;
    this.#size = { width: control.offsetWidth, height: control.offsetHeight };
    this.#slots = items.map((el) => ({ left: el.offsetLeft, width: el.offsetWidth }));
    if (copies.some((el, i) => el !== this.#copies[i])) {
      for (const rel of this.#releases.splice(1)) rel();
      for (const el of copies) this.#releases.push(this.#engine.drive(el));
      this.#copies = [...copies];
    }
    if (!this.#pressing && this.#selected >= 0) {
      this.#x.jump(this.#centerOf(this.#selected));
      this.#wake();
    }
  }

  #tick = (dt) => {
    const moving = [this.#x.step(dt, 0.01), this.#flex.step(dt)].includes(true);
    if (this.#pendingLower && Math.abs(this.#x.value - this.#x.target) < 8) {
      this.#pendingLower = false;
      this.#lens.lower();
    }
    const { width, height } = this.#size;
    const rest = [this.#slots[Math.max(0, this.#selected)]?.width ?? width, Math.max(0, height - 8)];
    const lifted = [rest[0] + LENS_GROW_RATIO * height, rest[1] + LENS_GROW_RATIO * height];
    this.#lens.place({ x: this.#x.value, y: height / 2 }, rest, lifted);
    const lensMoving = this.#lens.step(dt);
    const scale = `scale(${1 + TINTED_SCALE_BOOST * clamp01(this.#lens.size.value)})`;
    if (scale !== this.#lastScale) {
      this.#lastScale = scale;
      for (const el of this.#copies) el.style.transform = scale;
    }
    this.#elFlex.apply(this.#flex);
    this.#setGlow(this.#flex.light);
    return lensMoving || moving || this.#pressing;
  };

  #wake() {
    this.#engine.animate(this.#tick);
  }

  remove() {
    this.#unbindPointer();
    for (const rel of this.#releases) rel();
    this.#engine.roles.delete(this.#parts.row);
    this.#engine.roles.delete(this.#parts.tinted);
    this.#lens.remove();
  }
}

export function isLiquidGlassSupported() {
  try {
    if (typeof OffscreenCanvas === "undefined") return false;
    if (typeof CSS === "undefined" || !CSS.supports("color", "light-dark(#000, #fff)")) return false;
    const c = document.createElement("canvas");
    return Boolean(c.getContext("webgl2"));
  } catch {
    return false;
  }
}

export function mountLiquidGlassTabBar(controlEl, options = {}) {
  const pill = controlEl.querySelector("[data-lg-pill]");
  const row = controlEl.querySelector('[data-lg-tabs]:not([data-lg-tabs="tinted"])');
  const tinted = controlEl.querySelector('[data-lg-tabs="tinted"]');
  if (!pill || !row || !tinted) {
    throw new Error("Liquid Glass TabBar requires [data-lg-pill], [data-lg-tabs], and [data-lg-tabs='tinted']");
  }

  const engine = theEngine();
  const surface = engine.add(controlEl, {
    material: options.material || "regular",
    appearance: options.appearance || "auto",
    tint: options.tint,
    radius: options.radius || "capsule",
  });

  const getItems = () => [...row.querySelectorAll("[data-lg-item]")];
  const getCopies = () => [...tinted.querySelectorAll("[data-lg-item]")];

  const motion = new TabsMotion(
    engine,
    (glow) => {
      surface.glow = glow;
    },
    { control: controlEl, pill, row, tinted },
    (idx) => {
      const items = getItems();
      const chosen = items[idx];
      if (!chosen) return;
      if (typeof options.onSelect === "function") {
        options.onSelect(chosen.dataset.lgItem || "", idx);
      }
    }
  );

  const relayout = () => motion.layout(getItems(), getCopies());
  relayout();
  const ro = new ResizeObserver(relayout);
  ro.observe(controlEl);
  if (typeof options.initialIndex === "number" && options.initialIndex >= 0) {
    motion.select(options.initialIndex);
  }

  return {
    surface,
    select(keyOrIndex) {
      const items = getItems();
      const idx =
        typeof keyOrIndex === "number"
          ? keyOrIndex
          : items.findIndex((el) => el.dataset.lgItem === keyOrIndex);
      if (idx >= 0) {
        motion.select(idx);
      }
    },
    update(opts) {
      surface.options = { ...surface.options, ...opts };
      engine.invalidate();
    },
    refresh() {
      relayout();
      engine.invalidate();
    },
    remove() {
      ro.disconnect();
      motion.remove();
      engine.remove(surface);
    },
  };
}
