'use strict';
// Motion has no background loop. Frames are requested only while a value or pointer changes.
window.AgentBoxMotion = (() => {
  const ease = 'cubic-bezier(.16,1,.3,1)';
  const values = new Map(), counters = new Map(), observed = new Map(), animations = new Map();
  const revealed = new WeakSet(), visitedCounters = new Set();
  let frame = 0, pointerFrame = 0, spotlight = null, pointer = null;
  function play(element, keyframes, options = {}) {
    if (!element?.isConnected || !element.animate || document.hidden) return;
    animations.get(element)?.cancel();
    const animation = element.animate(keyframes, { duration: 520, easing: ease, ...options });
    animations.set(element, animation);
    const clear = () => { if (animations.get(element) === animation) animations.delete(element); };
    animation.addEventListener('finish', clear, { once: true });
    animation.addEventListener('cancel', clear, { once: true });
    return animation;
  }
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      const delay = observed.get(entry.target) || 0;
      observer.unobserve(entry.target); observed.delete(entry.target);
      play(entry.target, [{ opacity: 0, transform: 'translateY(18px) scale(.985)' }, { opacity: 1, transform: 'translateY(0) scale(1)' }], { delay });
    }
  }, { threshold: .08 });
  const format = (value, kind) => {
    const integer = Math.max(0, kind === 'duration' ? Math.floor(value) : Math.round(value));
    if (kind === 'duration') return integer >= 3600 ? `${Math.floor(integer / 3600)} ч ${Math.floor(integer % 3600 / 60)} мин` : integer >= 60 ? `${Math.floor(integer / 60)} мин ${integer % 60} с` : `${integer} с`;
    return (kind === 'tokens' ? '≈ ' : '') + integer.toLocaleString('ru-RU');
  };
  function tick(now) {
    frame = 0;
    for (const [element, counter] of counters) {
      if (!element.isConnected) { counters.delete(element); continue; }
      const progress = Math.min(1, Math.max(0, (now - counter.start) / counter.duration));
      const value = counter.from + (counter.to - counter.from) * (1 - Math.pow(1 - progress, 3));
      element.textContent = format(value, counter.kind);
      values.set(counter.key, value);
      if (progress === 1) counters.delete(element);
    }
    if (counters.size) frame = requestAnimationFrame(tick);
  }
  function updateCounters(root, entrance) {
    for (const element of root.querySelectorAll('[data-counter-key]')) {
      const key = element.dataset.counterKey, to = Number(element.dataset.counterValue) || 0, kind = element.dataset.counterFormat;
      const existing = counters.get(element);
      if (existing?.to === to) continue;
      const from = entrance && !visitedCounters.has(key) ? 0 : values.get(key) ?? to;
      if (entrance) visitedCounters.add(key);
      if (Math.abs(from - to) < .01 || document.hidden) {
        element.textContent = format(to, kind); values.set(key, to); counters.delete(element); continue;
      }
      counters.set(element, { key, kind, from, to, start: performance.now(), duration: entrance ? 850 : 480 });
    }
    if (counters.size && !frame && !document.hidden) frame = requestAnimationFrame(tick);
  }
  function mount(root, { entrance = false } = {}) {
    if (!root) return;
    for (const element of observed.keys()) if (!element.isConnected) { observer.unobserve(element); observed.delete(element); }
    for (const [element, animation] of animations) if (!element.isConnected) { animation.cancel(); animations.delete(element); }
    for (const element of counters.keys()) if (!element.isConnected) counters.delete(element);
    if (entrance) {
      const targets = root.querySelectorAll('.usage-metrics .metric-card, .page-grid .panel, .agent-profile-editor, .profile-option, .artifact-card, .record-item, .tool-row');
      let index = 0;
      for (const element of targets) {
        if (revealed.has(element)) continue;
        revealed.add(element); observed.set(element, Math.min(index++ % 8 * 42, 210)); observer.observe(element);
      }
    }
    updateCounters(root, entrance);
    root.querySelectorAll('[data-meter]').forEach(meter => { meter.style.width = `${Math.min(100, Math.max(0, Number(meter.dataset.meter) || 0))}%`; });
    root.querySelectorAll('[data-bar-height]').forEach((bar, index) => {
      bar.style.height = `${bar.dataset.barHeight}%`;
      if (entrance) play(bar, [{ transform: 'scaleY(0)' }, { transform: 'scaleY(1)' }], { duration: 800, delay: index * 55 });
    });
  }
  function feedback(element, error = false) {
    play(element, error ? [{ translate: '0 0' }, { translate: '-5px 0', offset: .25 }, { translate: '4px 0', offset: .5 }, { translate: '0 0' }] : [{ opacity: 0, translate: '0 16px', scale: '.97' }, { opacity: 1, translate: '0 0', scale: '1' }], { duration: error ? 380 : 420 });
  }
  function positions(root) {
    return new Map([...(root?.querySelectorAll('.artifact-card') || [])].map(element => [element.dataset.id, element.getBoundingClientRect()]));
  }
  function reflow(root, before) {
    if (!root || !before) return;
    for (const [index, element] of [...root.querySelectorAll('.artifact-card')].entries()) {
      const previous = before.get(element.dataset.id), next = element.getBoundingClientRect();
      if (!previous) {
        play(element, [{ opacity: 0, transform: 'translateY(15px) scale(.97)' }, { opacity: 1, transform: 'none' }], { delay: Math.min(index * 35, 175) });
      } else if (next.width && previous.width && (Math.abs(previous.x - next.x) > 1 || Math.abs(previous.y - next.y) > 1 || Math.abs(previous.width - next.width) > 1)) {
        play(element, [{ transformOrigin: 'top left', transform: `translate(${previous.x - next.x}px,${previous.y - next.y}px) scale(${previous.width / next.width},${previous.height / next.height})` }, { transformOrigin: 'top left', transform: 'none' }], { duration: 620 });
      }
    }
  }
  function clearSpotlight() {
    spotlight?.classList.remove('motion-spotlight'); spotlight = null; pointer = null;
  }
  document.addEventListener('pointermove', event => {
    if (event.pointerType === 'touch' || document.hidden) return;
    const card = event.target.closest?.('.metric-card, .panel');
    if (spotlight !== card) { clearSpotlight(); spotlight = card; }
    if (!card) return;
    pointer = { x: event.clientX, y: event.clientY };
    if (pointerFrame) return;
    pointerFrame = requestAnimationFrame(() => {
      pointerFrame = 0;
      if (!spotlight?.isConnected || !pointer) return;
      const rect = spotlight.getBoundingClientRect();
      spotlight.style.setProperty('--pointer-x', `${pointer.x - rect.left}px`);
      spotlight.style.setProperty('--pointer-y', `${pointer.y - rect.top}px`);
      spotlight.classList.add('motion-spotlight');
    });
  }, { passive: true });
  document.addEventListener('pointerleave', clearSpotlight);
  document.addEventListener('click', event => {
    const button = event.target.closest?.('.btn, .nav-item, .icon-button');
    const symbol = button?.querySelector('.icon');
    if (symbol && !button.disabled) play(symbol, [{ scale: '.86', rotate: '-8deg' }, { scale: '1.12', rotate: '3deg', offset: .55 }, { scale: '1', rotate: '0deg' }], { duration: 460 });
  });
  document.addEventListener('visibilitychange', () => {
    document.documentElement.toggleAttribute('data-motion-paused', document.hidden);
    if (!document.hidden) return;
    clearSpotlight(); cancelAnimationFrame(frame); frame = 0;
    cancelAnimationFrame(pointerFrame); pointerFrame = 0;
    for (const [element, counter] of counters) { element.textContent = format(counter.to, counter.kind); values.set(counter.key, counter.to); }
    counters.clear();
    for (const animation of animations.values()) animation.finish();
    animations.clear();
  });
  return { mount, feedback, positions, reflow, get pending() { return { counters: counters.size, reveals: observed.size, animations: animations.size, frame: Boolean(frame || pointerFrame) }; } };
})();
