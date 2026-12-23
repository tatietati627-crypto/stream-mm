import { d as e, t } from "./engine-zniq-GV3.js";
// src/index.ts
function n(n, { interactive: r, ...i } = {}) {
	let a = t(), o = a.add(n, i), s = r ? e(a, n, (e) => {
		o.glow = e;
	}) : void 0;
	return {
		get tone() {
			return o.tone;
		},
		onTone: (e) => o.onTone(e),
		update(e) {
			o.options = e, a.invalidate();
		},
		remove() {
			s?.(), a.remove(o);
		}
	};
}
var r = () => t().drawn(), i = () => t().invalidate(), a = (e) => t().animate(e), o = (e) => {
	t().backdrop = e;
};
export { a as animateGlass, n as glass, r as glassDrawn, i as refreshGlass, o as setGlassBackdrop };
