import Alpine from 'alpinejs';

window.Alpine = Alpine;
Alpine.data('cmsImageField', () => ({
  csrf: '',
  filename: '',
  previewUrl: '',
  search: '',
  items: [],
  candidate: null,
  page: 1,
  hasMore: false,
  loading: false,
  uploading: false,
  message: '',
  pickerMessage: '',
  returnFocus: null,

  init(root) {
    this.csrf = root.dataset.csrf;
    this.filename = root.dataset.currentFilename;
    this.previewUrl = root.dataset.currentPreview;
  },

  async openPicker(button) {
    this.returnFocus = button;
    this.search = '';
    this.candidate = null;
    this.items = [];
    this.$refs.dialog.showModal();
    await this.load(1);
    this.candidate =
      this.items.find((item) => item.id === this.$refs.value.value) || null;
    this.$refs.dialog.querySelector('input[type="search"]')?.focus();
  },

  async load(page, append = false) {
    this.loading = true;
    this.pickerMessage = 'Loading media library…';
    try {
      const params = new URLSearchParams({
        search: this.search,
        page: String(page),
      });
      const response = await fetch(`/admin/media/library?${params}`, {
        credentials: 'same-origin',
        headers: { Accept: 'application/json' },
      });
      if (
        !response.ok ||
        !response.headers.get('content-type')?.includes('application/json')
      )
        throw new Error(
          'The media library could not be loaded. Reload and try again.',
        );
      const data = await response.json();
      this.items = append ? [...this.items, ...data.items] : data.items;
      if (
        this.candidate &&
        !this.items.some((item) => item.id === this.candidate.id)
      ) {
        this.candidate = null;
      }
      this.page = data.page;
      this.hasMore = data.has_more;
      this.pickerMessage = this.items.length
        ? `${this.items.length} image${this.items.length === 1 ? '' : 's'} shown.`
        : 'No images match this search.';
    } catch (error) {
      this.pickerMessage =
        error.message || 'The media library could not be loaded.';
      this.items = append ? this.items : [];
    } finally {
      this.loading = false;
    }
  },

  async upload(event) {
    const file = event.target.files?.[0];
    if (!file) return;
    this.uploading = true;
    this.message = 'Uploading image…';
    const form = new FormData();
    form.set('csrf', this.csrf);
    form.set('action', 'upload');
    form.set('upload', file);
    try {
      const response = await fetch('/admin/media?picker=1', {
        method: 'POST',
        body: form,
        credentials: 'same-origin',
        headers: { Accept: 'application/json' },
      });
      if (!response.headers.get('content-type')?.includes('application/json')) {
        throw new Error(
          'Your admin session may have expired. Reload and sign in again.',
        );
      }
      const data = await response.json();
      if (!response.ok)
        throw new Error(data.error || 'The image could not be uploaded.');
      this.apply(data.item);
      this.message = `${data.item.filename} uploaded and selected. Save or publish to apply it.`;
    } catch (error) {
      this.message = error.message || 'The image could not be uploaded.';
    } finally {
      this.uploading = false;
      event.target.value = '';
    }
  },

  apply(item) {
    this.$refs.value.value = item.id;
    this.$refs.value.dispatchEvent(new Event('input', { bubbles: true }));
    this.$refs.value.dispatchEvent(new Event('change', { bubbles: true }));
    this.filename = item.filename;
    this.previewUrl = item.preview_url;
  },

  select() {
    if (!this.candidate) return;
    this.apply(this.candidate);
    this.message = `${this.candidate.filename} selected. Save or publish to apply it.`;
    this.$refs.dialog.close();
  },

  clear() {
    this.$refs.value.value = '';
    this.$refs.value.dispatchEvent(new Event('input', { bubbles: true }));
    this.$refs.value.dispatchEvent(new Event('change', { bubbles: true }));
    this.filename = '';
    this.previewUrl = '';
    this.message =
      'Image removed from this section. Save or publish to apply the change.';
  },

  cancel() {
    this.candidate = null;
    this.$refs.dialog.close();
  },

  onClose() {
    this.candidate = null;
    this.returnFocus?.focus();
  },

  metadata(item) {
    const size = `${Math.max(1, Math.round(item.size / 1024))} KB`;
    return item.width && item.height
      ? `${item.width} × ${item.height} px · ${size}`
      : size;
  },
}));

const initServicePhoneScroll = () => {
  const section = document.querySelector('[data-services-section]');
  const stage = section?.querySelector('[data-service-stage]');
  const scene = section?.querySelector('[data-service-scene]');
  const board = section?.querySelector('[data-service-board]');
  const windowFrame = section?.querySelector('[data-service-window]');
  const sectionIntro = section?.querySelector(':scope > .section-intro');
  const phones = [...(section?.querySelectorAll('[data-service-phone]') || [])];
  const slides = [
    ...(section?.querySelectorAll('[data-service-showcase]') || []),
  ];
  if (
    !section ||
    !stage ||
    !scene ||
    !board ||
    !windowFrame ||
    !sectionIntro ||
    phones.length !== 4 ||
    slides.length !== 4
  )
    return;

  if (typeof window.matchMedia !== 'function') return;

  const motionQuery = window.matchMedia(
    '(min-width: 1000px) and (prefers-reduced-motion: no-preference)',
  );
  const mobileMotionQuery = window.matchMedia(
    '(max-width: 640px) and (orientation: portrait) and (prefers-reduced-motion: no-preference)',
  );
  let active = false;
  let activeMode = '';
  let disposed = false;
  let scrollFrame = 0;
  let measureFrame = 0;
  let progress = 0;
  let targetProgress = 0;
  let distance = 0;
  let startScrollY = 0;
  let mobileTravel = 0;
  let mobileEntry = 0;
  let mobileHandoff = 0;
  let mobileHold = 0;

  const clamp = (value) => Math.min(1, Math.max(0, value));
  const smoothstep = (value) =>
    value < 0.5 ? 2 * value * value : 1 - (-2 * value + 2) ** 2 / 2;

  const restoreIntro = () => {
    if (sectionIntro.parentElement === scene) {
      section.insertBefore(sectionIntro, stage);
    }
  };

  const clearPhoneState = () => {
    active = false;
    activeMode = '';
    section.classList.remove(
      'service-scroll-enhanced',
      'service-mobile-layout',
      'service-mobile-scroll-enhanced',
    );
    restoreIntro();
    stage.style.removeProperty('--service-scene-height');
    stage.style.removeProperty('--service-scroll-distance');
    stage.style.removeProperty('--service-mobile-window-height');
    for (const phone of phones) {
      for (const property of [
        '--phone-alpha',
        '--phone-rise',
        '--phone-shift',
        '--phone-tilt',
        '--phone-shadow',
        '--phone-shadow-scale',
      ]) {
        phone.style.removeProperty(property);
      }
    }
    for (const slide of slides) {
      slide.style.removeProperty('--service-slide-x');
    }
  };

  const paint = (value) => {
    const duration = 0.29;
    const step = 0.215;
    phones.forEach((phone, index) => {
      const local = smoothstep(clamp((value - index * step) / duration));
      const side = index % 2 === 0 ? -1 : 1;
      const tilt = [-0.8, 0.7, -0.5, 0.4][index];
      const preview = index === 0 ? 0.32 : 0;
      phone.style.setProperty(
        '--phone-alpha',
        `${(preview + local * (1 - preview)).toFixed(3)}`,
      );
      phone.style.setProperty(
        '--phone-rise',
        `${((1 - local) * 52).toFixed(2)}px`,
      );
      phone.style.setProperty(
        '--phone-shift',
        `${((1 - local) * side * 12).toFixed(2)}px`,
      );
      phone.style.setProperty(
        '--phone-tilt',
        `${((1 - local) * side * 3.4 + local * tilt).toFixed(2)}deg`,
      );
      phone.style.setProperty(
        '--phone-shadow',
        `${(0.16 + local * 0.13).toFixed(3)}`,
      );
      phone.style.setProperty(
        '--phone-shadow-scale',
        `${(0.88 + local * 0.12).toFixed(3)}`,
      );
    });
  };

  const readTarget = () => {
    scrollFrame = 0;
    if (!active || disposed) return;
    targetProgress = clamp(
      (window.scrollY - startScrollY) / Math.max(1, distance),
    );
    if (activeMode === 'mobile') {
      progress = targetProgress;
      paintMobile(progress);
      return;
    }
    const gap = targetProgress - progress;
    progress += gap * 0.34;
    if (Math.abs(gap) < 0.001) {
      progress = targetProgress;
      paint(progress);
      return;
    }
    paint(progress);
    scrollFrame = requestAnimationFrame(readTarget);
  };

  const scheduleProgress = () => {
    if (!active || scrollFrame || disposed) return;
    scrollFrame = requestAnimationFrame(readTarget);
  };

  const paintMobile = (value) => {
    const x = Array(4).fill(mobileTravel);
    const entryEnd = mobileEntry;
    const scrollAt = value * distance;

    if (scrollAt < entryEnd) {
      const p = smoothstep(clamp(scrollAt / entryEnd));
      x[0] = mobileTravel * (1 - p);
    } else {
      x[0] = 0;
      let cursor = entryEnd + mobileHold;
      for (let handoff = 0; handoff < 3; handoff += 1) {
        const handoffEnd = cursor + mobileHandoff;
        const outgoing = handoff;
        const incoming = handoff + 1;
        if (scrollAt < handoffEnd) {
          const p = smoothstep(clamp((scrollAt - cursor) / mobileHandoff));
          x[outgoing] = -mobileTravel * p;
          x[incoming] = mobileTravel * (1 - p);
          break;
        }
        x[outgoing] = -mobileTravel;
        x[incoming] = 0;
        cursor = handoffEnd + mobileHold;
      }
    }

    slides.forEach((slide, index) => {
      slide.style.setProperty('--service-slide-x', `${x[index].toFixed(2)}px`);
    });
  };

  const updateMode = () => {
    measureFrame = 0;
    if (disposed) return;
    clearPhoneState();

    try {
      const screenArt = [...board.querySelectorAll('img')];
      if (
        screenArt.some((image) => !image.complete) ||
        screenArt.some((image) => !image.naturalWidth)
      )
        return;

      if (mobileMotionQuery.matches) {
        scene.insertBefore(sectionIntro, scene.firstChild);
        section.classList.add('service-mobile-layout');
        const sceneHeight = Math.ceil(scene.getBoundingClientRect().height);
        const availableHeight = Math.floor(window.innerHeight - 24);
        const viewportWidth = Math.floor(
          windowFrame.getBoundingClientRect().width,
        );
        const phoneWidth = Math.ceil(phones[0].getBoundingClientRect().width);
        const windowHeight = Math.ceil(
          windowFrame.getBoundingClientRect().height,
        );
        const titleHeights = slides.map((slide) => {
          const phoneHeight = slide
            .querySelector('[data-service-phone]')
            .getBoundingClientRect().height;
          const label = slide.querySelector('.service-label');
          return phoneHeight + label.getBoundingClientRect().height + 8;
        });
        const maxCardHeight = Math.ceil(Math.max(...titleHeights));
        const widthFits = viewportWidth >= phoneWidth + 36;
        const heightFits =
          sceneHeight <= availableHeight && windowHeight >= maxCardHeight;
        if (!widthFits || !heightFits) {
          clearPhoneState();
          return;
        }

        mobileTravel = Math.ceil((viewportWidth + phoneWidth) / 2) + 2;
        mobileHold = Math.max(38, Math.min(54, window.innerHeight * 0.07));
        mobileEntry = mobileTravel * 0.55;
        mobileHandoff = mobileTravel * 0.58;
        const baseDistance =
          mobileEntry + mobileHold + 3 * (mobileHandoff + mobileHold);
        const distanceLimit = window.innerHeight * 1.08;
        const scale = Math.min(1, distanceLimit / baseDistance);
        mobileEntry *= scale;
        mobileHandoff *= scale;
        mobileHold *= scale;
        distance = Math.ceil(
          mobileEntry + mobileHold + 3 * (mobileHandoff + mobileHold),
        );
        startScrollY = window.scrollY + stage.getBoundingClientRect().top;
        progress = clamp((window.scrollY - startScrollY) / distance);
        targetProgress = progress;
        stage.style.setProperty(
          '--service-scene-height',
          `${availableHeight}px`,
        );
        stage.style.setProperty('--service-scroll-distance', `${distance}px`);
        stage.style.setProperty(
          '--service-mobile-window-height',
          `${windowHeight}px`,
        );
        section.classList.add('service-mobile-scroll-enhanced');
        active = true;
        activeMode = 'mobile';
        paintMobile(progress);
        scheduleProgress();
        return;
      }

      if (!motionQuery.matches) return;
      const sceneHeight = Math.ceil(scene.getBoundingClientRect().height);
      const availableHeight = Math.floor(window.innerHeight - 32);
      if (sceneHeight > availableHeight || window.innerWidth < 1000) return;

      startScrollY = window.scrollY + stage.getBoundingClientRect().top;
      distance = Math.round(Math.min(window.innerHeight * 1.2, 1000));
      stage.style.setProperty('--service-scene-height', `${availableHeight}px`);
      stage.style.setProperty('--service-scroll-distance', `${distance}px`);
      progress = 0;
      targetProgress = 0;
      section.classList.add('service-scroll-enhanced');
      active = true;
      activeMode = 'desktop';
      paint(0);
      scheduleProgress();
    } catch {
      clearPhoneState();
    }
  };

  const scheduleMode = () => {
    if (measureFrame || disposed) return;
    measureFrame = requestAnimationFrame(updateMode);
  };

  const cleanup = () => {
    disposed = true;
    clearPhoneState();
    if (scrollFrame) cancelAnimationFrame(scrollFrame);
    if (measureFrame) cancelAnimationFrame(measureFrame);
    window.removeEventListener('scroll', scheduleProgress);
    window.removeEventListener('resize', scheduleMode);
    window.removeEventListener('orientationchange', scheduleMode);
    window.removeEventListener('pagehide', cleanup);
    if (motionQuery.removeEventListener) {
      motionQuery.removeEventListener('change', scheduleMode);
    } else {
      motionQuery.removeListener?.(scheduleMode);
    }
    if (mobileMotionQuery.removeEventListener) {
      mobileMotionQuery.removeEventListener('change', scheduleMode);
    } else {
      mobileMotionQuery.removeListener?.(scheduleMode);
    }
    resizeObserver?.disconnect();
  };

  const resizeObserver =
    typeof ResizeObserver === 'undefined'
      ? null
      : new ResizeObserver(scheduleMode);
  resizeObserver?.observe(board);
  window.addEventListener('scroll', scheduleProgress, { passive: true });
  window.addEventListener('resize', scheduleMode, { passive: true });
  window.addEventListener('orientationchange', scheduleMode, { passive: true });
  window.addEventListener('pagehide', cleanup, { once: true });
  if (motionQuery.addEventListener) {
    motionQuery.addEventListener('change', scheduleMode);
  } else {
    motionQuery.addListener?.(scheduleMode);
  }
  if (mobileMotionQuery.addEventListener) {
    mobileMotionQuery.addEventListener('change', scheduleMode);
  } else {
    mobileMotionQuery.addListener?.(scheduleMode);
  }
  for (const image of board.querySelectorAll('img')) {
    if (!image.complete) {
      image.addEventListener('load', scheduleMode, { once: true });
      image.addEventListener('error', scheduleMode, { once: true });
    }
  }
  document.fonts?.ready.then(scheduleMode);
  scheduleMode();
};

initServicePhoneScroll();
Alpine.start();
