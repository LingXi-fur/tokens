/* ---- Token 山境纯 Canvas 2D 地形引擎 TerrainCore ----
   纯函数与纯 Canvas 2D 绘制核心（零 WebGL、零外部依赖、不读写 DOM/存储）：
   - 输入每日序列（来自 CostCore / 看板现有每日聚合）与主题色，输出高程网格、峰值定位与 2.5D 地形绘制。
   - 主山脊轮廓由真实每日用量严格驱动，峰值列锚定实际最高日，噪声仅作极细微岩面质感，远山保留层次雾化。
   - 支持 91 天与 1720+ 天（10×）峰值保留重采样；单帧重绘仅在数据/视角/悬停变化时触发，无常驻动画循环。 */
(function (global) {
  'use strict';

  const DEFAULT_CAMERA = Object.freeze({ yaw: -0.055, pitch: 0.31 });
  const CAMERA_LIMITS = Object.freeze({
    yawMin: -0.36,
    yawMax: 0.36,
    pitchMin: 0.16,
    pitchMax: 0.56,
  });

  function clamp(v, lo, hi) {
    return v < lo ? lo : (v > hi ? hi : v);
  }

  function lerp(a, b, t) {
    return a + (b - a) * t;
  }

  function smoothstep(e0, e1, x) {
    const t = clamp((x - e0) / (e1 - e0), 0, 1);
    return t * t * (3 - 2 * t);
  }

  function clampCamera(yaw, pitch) {
    const y = Number.isFinite(yaw) ? yaw : DEFAULT_CAMERA.yaw;
    const p = Number.isFinite(pitch) ? pitch : DEFAULT_CAMERA.pitch;
    return {
      yaw: clamp(y, CAMERA_LIMITS.yawMin, CAMERA_LIMITS.yawMax),
      pitch: clamp(p, CAMERA_LIMITS.pitchMin, CAMERA_LIMITS.pitchMax),
    };
  }

  /* 确定性低幅微质感函数（只用于岩面极细微明暗层次，不扰动主山脊数据高度）。 */
  function microWave(u, seed) {
    return (
      Math.sin(u * 13.7 + seed * 2.13) * 0.55 +
      Math.sin(u * 29.3 + seed * 5.71) * 0.30 +
      Math.sin(u * 53.1 + seed * 1.37) * 0.15
    );
  }

  /* 按口径提取非负有限数值序列，严格复用外部已算好的每日 cost / tokens。 */
  function extractSeriesValues(series, metric) {
    if (!Array.isArray(series) || !series.length) return [];
    const useCost = metric === 'cost';
    const out = new Array(series.length);
    for (let i = 0; i < series.length; i++) {
      const item = series[i];
      const raw = item ? (useCost ? item.cost : item.tokens) : 0;
      const n = Number(raw);
      out[i] = Number.isFinite(n) && n > 0 ? n : 0;
    }
    return out;
  }

  /* 精确峰值定位（直接在原始每日序列上查找，零平滑偏移；平局取最早峰日）。 */
  function findPeak(series, metric) {
    if (!Array.isArray(series) || !series.length) return null;
    const vals = extractSeriesValues(series, metric);
    let bestIdx = 0;
    let bestVal = vals[0];
    for (let i = 1; i < vals.length; i++) {
      if (vals[i] > bestVal) {
        bestVal = vals[i];
        bestIdx = i;
      }
    }
    const item = series[bestIdx] || {};
    return {
      index: bestIdx,
      date: typeof item.date === 'string' ? item.date : '',
      value: bestVal,
      maxVal: bestVal,
      allZero: !(bestVal > 0),
      item,
    };
  }

  /* 高斯核一维平滑（纯函数，用于远景宏观趋势与极轻坡肩过渡）。 */
  function smoothArray(src, radius, sigma) {
    const n = src.length;
    const out = new Float32Array(n);
    if (!n) return out;
    if (radius <= 0) {
      for (let i = 0; i < n; i++) out[i] = src[i];
      return out;
    }
    const denom = 2 * sigma * sigma;
    const weights = new Float32Array(radius * 2 + 1);
    for (let k = -radius; k <= radius; k++) {
      weights[k + radius] = Math.exp(-(k * k) / denom);
    }
    for (let i = 0; i < n; i++) {
      let acc = 0;
      let wsum = 0;
      for (let k = -radius; k <= radius; k++) {
        const j = clamp(i + k, 0, n - 1);
        const w = weights[k + radius];
        acc += src[j] * w;
        wsum += w;
      }
      out[i] = wsum > 0 ? acc / wsum : src[i];
    }
    return out;
  }

  /* 任意天数 N（1..1720+）重采样到固定列数 cols 的归一化轮廓 [0..1]：
     - N > cols（如 10× 1720 天）采用峰值保留分桶（78% 桶最大值 + 22% 桶均值），绝不抹平单日尖峰；
     - N <= cols 采用余弦插值 + 轻坡肩，清晰读出每日起伏；
     - 始终把真实最高峰所在列锚定为 1.0，保证最高峰视觉与数据精确一致。 */
  function resampleProfile(values, cols, peakIndex) {
    const nx = Math.max(8, Math.round(cols || 96));
    const profile = new Float32Array(nx);
    const n = Array.isArray(values) ? values.length : 0;
    if (!n) return profile;

    let maxVal = 0;
    for (let i = 0; i < n; i++) {
      if (values[i] > maxVal) maxVal = values[i];
    }
    if (!(maxVal > 0)) return profile;

    if (n === 1) {
      for (let ix = 0; ix < nx; ix++) {
        const u = ix / (nx - 1);
        const d = (u - 0.5) / 0.22;
        profile[ix] = Math.exp(-(d * d));
      }
      return profile;
    }

    const raw = new Float32Array(nx);
    if (n > nx) {
      // 峰值保留分桶重采样，O(N) 线性时间
      for (let ix = 0; ix < nx; ix++) {
        const start = Math.floor((ix * n) / nx);
        const end = Math.max(start + 1, Math.floor(((ix + 1) * n) / nx));
        let bMax = 0;
        let bSum = 0;
        let cnt = 0;
        for (let j = start; j < end && j < n; j++) {
          const v = values[j] / maxVal;
          if (v > bMax) bMax = v;
          bSum += v;
          cnt++;
        }
        const bAvg = cnt > 0 ? bSum / cnt : 0;
        raw[ix] = bMax * 0.78 + bAvg * 0.22;
      }
    } else {
      for (let ix = 0; ix < nx; ix++) {
        const pos = (ix / (nx - 1)) * (n - 1);
        const i0 = Math.floor(pos);
        const i1 = Math.min(n - 1, i0 + 1);
        const frac = pos - i0;
        const t = (1 - Math.cos(frac * Math.PI)) * 0.5;
        raw[ix] = (values[i0] * (1 - t) + values[i1] * t) / maxVal;
      }
    }

    // 适度地质坡肩融合：让每日用量起伏长成宏伟舒展的阿尔卑斯山峰（非细针折线，亦绝不抹平高低趋势）
    const shoulder = smoothArray(raw, 2, 1.35);
    for (let ix = 0; ix < nx; ix++) {
      const blended = raw[ix] * 0.70 + shoulder[ix] * 0.30;
      // 温和幂次曲线（0.80）让中低用量日的起伏同样清晰可辨，同时保留主峰挺拔气势
      profile[ix] = Math.pow(clamp(blended, 0, 1), 0.80);
    }

    // 精确锚定真实峰值列至 1.0，使主峰位置和峰顶标注零偏移
    if (Number.isInteger(peakIndex) && peakIndex >= 0 && peakIndex < n) {
      const pkCol = clamp(Math.round((peakIndex / Math.max(1, n - 1)) * (nx - 1)), 0, nx - 1);
      profile[pkCol] = 1.0;
      // 给主峰两侧相邻列提供自然山肩托举，避免孤立 1px 细针
      if (pkCol > 0) profile[pkCol - 1] = Math.max(profile[pkCol - 1], 0.78);
      if (pkCol < nx - 1) profile[pkCol + 1] = Math.max(profile[pkCol + 1], 0.78);
    }

    return profile;
  }

  /* 构建多层 2.5D 高程网格（纯函数：每日序列 → 5 层有序山脉高程 + 坡度 + 峰值定位）。
     层序自远而近（Painter's Order）：
       0: far      — 远景雾化连峰（宏观平滑趋势 + 低频山影，强雾化）
       1: mid-back — 次景副山脊（中度平滑趋势，中雾化，衬托主峰立体感）
       2: main     — 核心数据主山脊（严格贴合每日用量起伏，清晰山脊线，主光照雕塑坡面）
       3: fore-mid — 前景低缓丘陵（不遮挡主山脊谷底，提供纵深）
       4: fore     — 近景谷沿（柔和过渡到卡片底面） */
  function buildElevationGrid(series, opts) {
    const cfg = opts || {};
    const metric = cfg.metric === 'cost' ? 'cost' : 'tokens';
    const cols = Math.max(16, Math.min(160, Math.round(cfg.cols || 96)));
    const safeSeries = Array.isArray(series) ? series : [];
    const values = extractSeriesValues(safeSeries, metric);
    const peak = findPeak(safeSeries, metric);
    const hasSignal = !!(peak && !peak.allZero);

    const mainProfile = resampleProfile(values, cols, peak ? peak.index : -1);
    const midBackProfile = smoothArray(mainProfile, 4, 2.6);
    const farProfile = smoothArray(mainProfile, 9, 5.2);
    const foreProfile = smoothArray(mainProfile, 6, 3.6);

    const peakCol = peak && safeSeries.length > 0
      ? clamp(Math.round((peak.index / Math.max(1, safeSeries.length - 1)) * (cols - 1)), 0, cols - 1)
      : 0;

    // 远景/前景层宽于视口（拖拽旋转时不出现矩形切块），主数据山脊收敛至视口安全区内，保证首尾日与末尾峰值完整可见且鼠标/触控可达
    const horizonXSpan = 4.65;
    const mainXSpan = 4.02;
    const layerSpecs = [
      { role: 'far', z: -1.16, fog: 0.76, skirtDZ: 0.50 },
      { role: 'mid-back', z: -0.58, fog: 0.44, skirtDZ: 0.48 },
      { role: 'main', z: 0.0, fog: 0.0, skirtDZ: 0.62 },
      { role: 'fore-mid', z: 0.56, fog: 0.0, skirtDZ: 0.38 },
      { role: 'fore', z: 0.98, fog: 0.0, skirtDZ: 0.28 },
    ];

    // 柔和远景山脊轮廓函数（低频三角岭感，自然融入远山雾，绝不喧宾夺主）
    function softAlpineSilhouette(u, phase, freq) {
      const a = 1 - Math.abs(((u * freq + phase) % 1) * 2 - 1);
      const b = 1 - Math.abs(((u * freq * 1.7 + phase * 2.3) % 1) * 2 - 1);
      return a * 0.65 + b * 0.35;
    }

    const layers = layerSpecs.map((spec, iz) => {
      const layerXSpan = spec.role === 'main' ? mainXSpan : horizonXSpan;
      const points = new Array(cols);
      const yArr = new Float32Array(cols);

      for (let ix = 0; ix < cols; ix++) {
        const u = ix / (cols - 1);
        const x = (u - 0.5) * layerXSpan;
        let y = 0;

        if (spec.role === 'far') {
          const sil = softAlpineSilhouette(u, 0.18, 2.6);
          const base = hasSignal ? 0.24 : 0.14;
          const macro = farProfile[clamp(ix - 4, 0, cols - 1)];
          y = base + macro * 0.36 + sil * 0.22;
        } else if (spec.role === 'mid-back') {
          const sil = softAlpineSilhouette(u, 0.52, 3.8);
          const base = hasSignal ? 0.16 : 0.09;
          const macro = midBackProfile[clamp(ix + 2, 0, cols - 1)];
          y = base + macro * 0.54 + sil * 0.14;
        } else if (spec.role === 'main') {
          // 主山脊：数据完全主导起伏（零高频碎噪），空数据时保持平静低矮山脚
          y = hasSignal ? (0.11 + mainProfile[ix] * 0.92) : 0.07;
        } else if (spec.role === 'fore-mid') {
          const gentle = 0.5 + 0.5 * microWave(u * 0.55, 6.2);
          y = 0.03 + (hasSignal ? foreProfile[ix] * 0.11 : 0) + gentle * 0.04;
        } else {
          const gentle = 0.5 + 0.5 * microWave(u * 0.45, 9.5);
          y = 0.012 + gentle * 0.022;
        }

        yArr[ix] = y;
        points[ix] = {
          x,
          y,
          z: spec.z,
          u,
          v: iz / (layerSpecs.length - 1),
          norm: spec.role === 'main' ? mainProfile[ix] : 0,
          slopeX: 0,
          grain: microWave(u * 1.15, iz * 4.3 + 0.7) * 0.02,
        };
      }

      // 计算平滑水平坡度 dh/dx，经一阶平滑消除条纹锯齿，塑造大片连贯阴阳坡面
      const dx = layerXSpan / (cols - 1);
      const rawSlope = new Float32Array(cols);
      for (let ix = 0; ix < cols; ix++) {
        const prev = yArr[Math.max(0, ix - 1)];
        const next = yArr[Math.min(cols - 1, ix + 1)];
        const span = (ix === 0 || ix === cols - 1) ? dx : 2 * dx;
        rawSlope[ix] = (next - prev) / span;
      }
      const smoothSlope = smoothArray(rawSlope, 2, 1.1);
      for (let ix = 0; ix < cols; ix++) {
        points[ix].slopeX = smoothSlope[ix];
      }

      return {
        index: iz,
        role: spec.role,
        z: spec.z,
        fog: spec.fog,
        skirtDZ: spec.skirtDZ,
        points,
      };
    });

    return {
      cols,
      layers,
      mainLayerIndex: 2,
      metric,
      seriesLength: safeSeries.length,
      hasSignal,
      peak: peak ? Object.assign({}, peak, { col: peakCol }) : null,
      profile: mainProfile,
    };
  }

  /* 3D 透视投影（支持偏航 yaw、俯仰 pitch 与生长动画系数 progress）。 */
  function projectPoint(pt, width, height, camera, progress) {
    const cam = clampCamera(camera && camera.yaw, camera && camera.pitch);
    const cosY = Math.cos(cam.yaw);
    const sinY = Math.sin(cam.yaw);
    const cosP = Math.cos(cam.pitch);
    const sinP = Math.sin(cam.pitch);
    const grow = progress === undefined ? 1 : clamp(progress, 0, 1);

    const py = pt.y * grow;
    const x1 = pt.x * cosY - pt.z * sinY;
    const z1 = pt.x * sinY + pt.z * cosY;
    const y2 = py * cosP - z1 * sinP;
    // 采用地形图垂直投影深度：保留真实 2.5D 透视纵深与前后层视差，同时保证山峰垂直立于对应日期正上方，绝不侧倾折返
    const camDist = 3.25;
    const depth = camDist + z1 * cosP;
    const isNarrow = width < 540;
    // 横向保证主数据山脊首尾完整落于画布内，纵向占画面中下 65% 并为最高峰标注留出顶部呼吸空间
    const focalX = width * (isNarrow ? 0.73 : 0.75);
    const focalY = Math.min(height * (isNarrow ? 1.85 : 1.92), width * 0.90);
    const invD = 1 / Math.max(0.85, depth);
    const sx = width * 0.5 + x1 * focalX * invD;
    const baseY = height * (isNarrow ? 0.85 : 0.84);
    const sy = baseY - y2 * focalY * invD;
    return { sx, sy, depth, x: pt.x, y: py, z: pt.z };
  }

  function hexToRgb(str, fallback) {
    if (typeof str !== 'string') return fallback;
    const s = str.trim();
    const hex = s.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
    if (hex) {
      let h = hex[1];
      if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
      return [
        parseInt(h.slice(0, 2), 16),
        parseInt(h.slice(2, 4), 16),
        parseInt(h.slice(4, 6), 16),
      ];
    }
    const rgb = s.match(/^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)/i);
    if (rgb) {
      return [
        clamp(Math.round(Number(rgb[1])), 0, 255),
        clamp(Math.round(Number(rgb[2])), 0, 255),
        clamp(Math.round(Number(rgb[3])), 0, 255),
      ];
    }
    return fallback;
  }

  function rgbStr(r, g, b, a) {
    const rr = clamp(Math.round(r), 0, 255);
    const gg = clamp(Math.round(g), 0, 255);
    const bb = clamp(Math.round(b), 0, 255);
    if (a === undefined || a >= 0.999) return `rgb(${rr},${gg},${bb})`;
    return `rgba(${rr},${gg},${bb},${clamp(a, 0, 1).toFixed(3)})`;
  }

  function mixRgb(a, b, t) {
    const k = clamp(t, 0, 1);
    return [
      lerp(a[0], b[0], k),
      lerp(a[1], b[1], k),
      lerp(a[2], b[2], k),
    ];
  }

  /* 暗色（黑曜石月光山脉）与柔和浅色（瑞士等高线石灰岩浮雕）纯中性调色板。
     严格遵循 spec.md：暗色零蓝紫偏色、浅色零大面积纯白 #FFFFFF、唯一主色来自主题 --accent。 */
  function resolveThemePalette(theme) {
    const t = theme || {};
    const isDark = t.isDark !== false;
    const accentRgb = hexToRgb(t.accent, isDark ? [10, 132, 255] : [0, 102, 204]);
    const surfaceRgb = hexToRgb(t.surface, isDark ? [28, 28, 30] : [246, 246, 248]);
    const textPrimary = t.textPrimary || (isDark ? '#F5F5F7' : '#1D1D1F');
    const textTertiary = t.textTertiary || '#6E6E73';

    if (isDark) {
      return {
        isDark: true,
        accent: rgbStr(accentRgb[0], accentRgb[1], accentRgb[2]),
        accentRgb,
        surface: rgbStr(surfaceRgb[0], surfaceRgb[1], surfaceRgb[2]),
        surfaceRgb,
        textPrimary,
        textTertiary,
        skyTop: '#121316',
        skyMid: '#18191D',
        skyBot: rgbStr(surfaceRgb[0], surfaceRgb[1], surfaceRgb[2]),
        fogRgb: [26, 27, 31],
        guideLine: 'rgba(255,255,255,0.065)',
        // 主山脊：清朗阳坡月岩 ↔ 深沉阴坡黑曜石
        mainLitRgb: [112, 119, 134],
        mainMidRgb: [58, 62, 71],
        mainShadowRgb: [27, 29, 34],
        valleyRgb: [21, 22, 26],
        farRgb: [46, 48, 56],
        midBackLitRgb: [76, 81, 92],
        midBackShadowRgb: [37, 39, 45],
        foreMidRgb: [26, 27, 31],
        foreRgb: [23, 24, 27],
        mainCrestStroke: 'rgba(245,245,247,0.88)',
        mainCrestGlow: rgbStr(accentRgb[0], accentRgb[1], accentRgb[2], 0.28),
        secondaryCrestStroke: 'rgba(245,245,247,0.20)',
        farCrestStroke: 'rgba(245,245,247,0.11)',
        contourStroke: 'rgba(245,245,247,0.065)',
        pinStem: 'rgba(245,245,247,0.48)',
        pinBg: 'rgba(28,28,30,0.92)',
        pinBorder: 'rgba(255,255,255,0.16)',
        pinText: '#F5F5F7',
      };
    }

    return {
      isDark: false,
      accent: rgbStr(accentRgb[0], accentRgb[1], accentRgb[2]),
      accentRgb,
      surface: rgbStr(surfaceRgb[0], surfaceRgb[1], surfaceRgb[2]),
      surfaceRgb,
      textPrimary,
      textTertiary,
      skyTop: '#DFE1E8',
      skyMid: '#E9EBF0',
      skyBot: rgbStr(surfaceRgb[0], surfaceRgb[1], surfaceRgb[2]),
      fogRgb: [232, 234, 240],
      guideLine: 'rgba(60,60,67,0.10)',
      // 柔和浅色：瑞士石灰岩雕刻感，阳坡冷石 ↔ 阴坡青灰岩（零纯白 #FFFFFF）
      mainLitRgb: [224, 227, 235],
      mainMidRgb: [184, 189, 202],
      mainShadowRgb: [134, 141, 156],
      valleyRgb: [232, 234, 240],
      farRgb: [202, 206, 217],
      midBackLitRgb: [204, 208, 220],
      midBackShadowRgb: [164, 170, 184],
      foreMidRgb: [216, 219, 227],
      foreRgb: [232, 234, 240],
      mainCrestStroke: 'rgba(29,29,31,0.74)',
      mainCrestGlow: rgbStr(accentRgb[0], accentRgb[1], accentRgb[2], 0.24),
      secondaryCrestStroke: 'rgba(29,29,31,0.18)',
      farCrestStroke: 'rgba(29,29,31,0.10)',
      contourStroke: 'rgba(29,29,31,0.075)',
      pinStem: 'rgba(29,29,31,0.38)',
      pinBg: 'rgba(246,246,248,0.94)',
      pinBorder: 'rgba(60,60,67,0.18)',
      pinText: '#1D1D1F',
    };
  }

  /* 根据当前主脊投影点，计算任意日期索引 dayIdx 的屏幕坐标（无需为 1720 天分配大数组）。 */
  function getDayPoint(dayIdx, seriesLength, mainCrestPts) {
    if (!mainCrestPts || !mainCrestPts.length || !seriesLength) return null;
    const clamped = clamp(Math.round(dayIdx), 0, seriesLength - 1);
    const u = seriesLength <= 1 ? 0.5 : clamped / (seriesLength - 1);
    const colF = u * (mainCrestPts.length - 1);
    const c0 = Math.floor(colF);
    const c1 = Math.min(mainCrestPts.length - 1, c0 + 1);
    const f = colF - c0;
    const p0 = mainCrestPts[c0];
    const p1 = mainCrestPts[c1];
    return {
      index: clamped,
      u,
      colF,
      sx: lerp(p0.sx, p1.sx, f),
      sy: lerp(p0.sy, p1.sy, f),
    };
  }

  /* 由指针局部 X 坐标反推最近日期索引（O(cols) 极速查找，91 天与 1720 天均 < 0.01ms）。 */
  function nearestDayIndex(localX, seriesLength, mainCrestPts) {
    if (!mainCrestPts || !mainCrestPts.length || !seriesLength) return 0;
    if (seriesLength === 1) return 0;
    const n = mainCrestPts.length;
    if (localX <= mainCrestPts[0].sx) return 0;
    if (localX >= mainCrestPts[n - 1].sx) return seriesLength - 1;

    let colF = 0;
    for (let i = 0; i < n - 1; i++) {
      const x0 = mainCrestPts[i].sx;
      const x1 = mainCrestPts[i + 1].sx;
      if ((localX >= x0 && localX <= x1) || (localX <= x0 && localX >= x1)) {
        const span = x1 - x0;
        const frac = Math.abs(span) > 1e-4 ? clamp((localX - x0) / span, 0, 1) : 0;
        colF = i + frac;
        break;
      }
    }
    const u = clamp(colF / (n - 1), 0, 1);
    return clamp(Math.round(u * (seriesLength - 1)), 0, seriesLength - 1);
  }

  /* 坡面法线光照因子 [0..1]：左上方阿尔卑斯斜射日光，随 yaw 自然联动，平滑无碎噪。 */
  function slopeLight(slopeX, yaw, grain) {
    // 坡面切线 T = (1, slopeX, 0)，主山脊朝前法线近似 N ∝ (-slopeX, 1, 0.55)
    const nx = -slopeX * 0.85;
    const ny = 1.0;
    const nz = 0.55;
    const inv = 1 / Math.hypot(nx, ny, nz);
    // 左上光源向量（随视角微调，增强拖拽时的真实立体感）
    const lx = -0.72 * Math.cos(yaw * 0.5) - 0.12;
    const ly = 0.54;
    const lz = 0.42;
    const ndotl = (nx * lx + ny * ly + nz * lz) * inv;
    return clamp(smoothstep(0.10, 0.90, ndotl) + (grain || 0), 0, 1);
  }

  function traceSmoothRidge(ctx, pts) {
    if (!pts.length) return;
    ctx.moveTo(pts[0].sx, pts[0].sy);
    if (pts.length === 2) {
      ctx.lineTo(pts[1].sx, pts[1].sy);
      return;
    }
    for (let i = 1; i < pts.length - 1; i++) {
      const mx = (pts[i].sx + pts[i + 1].sx) * 0.5;
      const my = (pts[i].sy + pts[i + 1].sy) * 0.5;
      ctx.quadraticCurveTo(pts[i].sx, pts[i].sy, mx, my);
    }
    const last = pts[pts.length - 1];
    ctx.lineTo(last.sx, last.sy);
  }

  function drawSummitPin(ctx, width, x, y, text, pal) {
    const stemH = y > 62 ? 26 : 16;
    const tipY = Math.max(26, y - stemH);

    ctx.save();
    ctx.strokeStyle = pal.pinStem;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x, y - 4);
    ctx.lineTo(x, tipY);
    ctx.stroke();

    ctx.beginPath();
    ctx.arc(x, y, 4.2, 0, Math.PI * 2);
    ctx.fillStyle = pal.accent;
    ctx.fill();
    ctx.lineWidth = 1.75;
    ctx.strokeStyle = pal.surface;
    ctx.stroke();

    ctx.font = '600 12px -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif';
    const tw = ctx.measureText(text).width;
    const pw = Math.ceil(tw + 16);
    const ph = 24;
    const px = clamp(x - pw * 0.5, 10, width - pw - 10);
    const py = Math.max(8, tipY - ph - 3);

    ctx.fillStyle = pal.pinBg;
    ctx.beginPath();
    if (typeof ctx.roundRect === 'function') {
      ctx.roundRect(px, py, pw, ph, 8);
    } else {
      ctx.rect(px, py, pw, ph);
    }
    ctx.fill();
    ctx.strokeStyle = pal.pinBorder;
    ctx.lineWidth = 1;
    ctx.stroke();

    ctx.fillStyle = pal.pinText;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(text, px + pw * 0.5, py + ph * 0.5 + 0.5);
    ctx.restore();
  }

  /* 主渲染函数：纯 Canvas 2D 绘制多层大气山脉、清晰主脊轮廓线、远山雾化、峰顶标注与悬停剖面。 */
  function renderTerrain(ctx, width, height, gridData, options) {
    if (!ctx || !(width > 8) || !(height > 8)) return { mainCrestPts: [], peakPoint: null, activePoint: null };
    const opts = options || {};
    const cam = clampCamera(opts.camera && opts.camera.yaw, opts.camera && opts.camera.pitch);
    const progress = opts.progress === undefined ? 1 : clamp(opts.progress, 0, 1);
    const pal = resolveThemePalette(opts.theme);

    ctx.clearRect(0, 0, width, height);

    // 1. 纯中性低反差天空与地平线雾层（零霓虹、零彩虹渐变）
    const sky = ctx.createLinearGradient(0, 0, 0, height);
    sky.addColorStop(0, pal.skyTop);
    sky.addColorStop(0.58, pal.skyMid);
    sky.addColorStop(1, pal.skyBot);
    ctx.fillStyle = sky;
    ctx.fillRect(0, 0, width, height);

    if (!gridData || !Array.isArray(gridData.layers) || !gridData.layers.length) {
      return { mainCrestPts: [], peakPoint: null, activePoint: null };
    }

    // 2. 两条极轻水平高程参照线（无垂直网格线，强化用量高低读数感）
    if (gridData.hasSignal) {
      const refTop = projectPoint({ x: 0, y: 1.015, z: 0 }, width, height, cam, 1);
      const refMid = projectPoint({ x: 0, y: 0.545, z: 0 }, width, height, cam, 1);
      ctx.save();
      ctx.strokeStyle = pal.guideLine;
      ctx.lineWidth = 1;
      [refTop.sy, refMid.sy].forEach(ry => {
        if (ry > 14 && ry < height - 28) {
          const yLine = Math.round(ry) + 0.5;
          ctx.beginPath();
          ctx.moveTo(10, yLine);
          ctx.lineTo(width - 10, yLine);
          ctx.stroke();
        }
      });
      ctx.restore();
    }

    const cols = gridData.cols;
    let mainCrestPts = [];
    let mainSkirtPts = [];

    // 3. 按 Painter's Order 自远而近绘制 5 层山脉
    for (let li = 0; li < gridData.layers.length; li++) {
      const layer = gridData.layers[li];
      const pts = layer.points;
      const crest = new Array(cols);
      const skirt = new Array(cols);
      let minSy = height;
      let maxSy = 0;

      for (let ix = 0; ix < cols; ix++) {
        const gp = pts[ix];
        const c = projectPoint(gp, width, height, cam, progress);
        crest[ix] = c;
        if (c.sy < minSy) minSy = c.sy;
        if (c.sy > maxSy) maxSy = c.sy;

        // 坡脚点沿坡势自然向外下方延展，形成金字塔状山坡与支脉，消除竖条纹感
        const spurX = gp.x + clamp(-gp.slopeX * 0.14, -0.22, 0.22);
        const sk = projectPoint(
          { x: spurX, y: Math.max(0, gp.y * 0.06), z: gp.z + layer.skirtDZ },
          width,
          height,
          cam,
          progress
        );
        skirt[ix] = sk;
      }

      if (layer.role === 'main') {
        mainCrestPts = crest;
        mainSkirtPts = skirt;
      }

      // A. 山体实底剪影填充（确保零缝隙锯齿）
      ctx.save();
      ctx.beginPath();
      traceSmoothRidge(ctx, crest);
      ctx.lineTo(width + 24, height + 8);
      ctx.lineTo(-24, height + 8);
      ctx.closePath();

      if (layer.role === 'far') {
        const farTop = mixRgb(pal.farRgb, pal.fogRgb, 0.48);
        const grad = ctx.createLinearGradient(0, minSy, 0, height);
        grad.addColorStop(0, rgbStr(farTop[0], farTop[1], farTop[2]));
        grad.addColorStop(0.75, rgbStr(pal.fogRgb[0], pal.fogRgb[1], pal.fogRgb[2]));
        grad.addColorStop(1, pal.skyBot);
        ctx.fillStyle = grad;
        ctx.fill();
      } else if (layer.role === 'mid-back') {
        const grad = ctx.createLinearGradient(0, minSy, 0, height);
        const mTop = mixRgb(pal.midBackShadowRgb, pal.fogRgb, 0.25);
        grad.addColorStop(0, rgbStr(mTop[0], mTop[1], mTop[2]));
        grad.addColorStop(0.85, rgbStr(pal.fogRgb[0], pal.fogRgb[1], pal.fogRgb[2]));
        grad.addColorStop(1, pal.skyBot);
        ctx.fillStyle = grad;
        ctx.fill();

        // 次山脊轻度阴阳坡面（柔雾包裹，烘托层次不喧宾夺主）
        ctx.clip();
        for (let ix = 0; ix < cols - 1; ix++) {
          const lit = slopeLight((pts[ix].slopeX + pts[ix + 1].slopeX) * 0.5, cam.yaw, pts[ix].grain * 0.5);
          const col = mixRgb(
            mixRgb(pal.midBackShadowRgb, pal.midBackLitRgb, lit),
            pal.fogRgb,
            layer.fog
          );
          const c0 = crest[ix], c1 = crest[ix + 1];
          const s0 = skirt[ix], s1 = skirt[ix + 1];
          ctx.fillStyle = rgbStr(col[0], col[1], col[2]);
          ctx.beginPath();
          ctx.moveTo(c0.sx - 0.5, c0.sy);
          ctx.lineTo(c1.sx + 0.5, c1.sy);
          ctx.lineTo(s1.sx + 0.5, s1.sy + 36);
          ctx.lineTo(s0.sx - 0.5, s0.sy + 36);
          ctx.closePath();
          ctx.fill();
        }
        const backMist = ctx.createLinearGradient(0, minSy, 0, height);
        backMist.addColorStop(0, rgbStr(pal.fogRgb[0], pal.fogRgb[1], pal.fogRgb[2], 0.08));
        backMist.addColorStop(0.62, rgbStr(pal.fogRgb[0], pal.fogRgb[1], pal.fogRgb[2], 0.62));
        backMist.addColorStop(1, rgbStr(pal.fogRgb[0], pal.fogRgb[1], pal.fogRgb[2], 0.90));
        ctx.fillStyle = backMist;
        ctx.fillRect(0, minSy, width, height - minSy);
      } else if (layer.role === 'main') {
        // 核心数据主山脊：先铺底色，再在剪影内绘清晰雕塑阴阳坡面 + 单次大气谷底渐隐 + 细微等高线
        const baseGrad = ctx.createLinearGradient(0, minSy, 0, height);
        baseGrad.addColorStop(0, rgbStr(pal.mainMidRgb[0], pal.mainMidRgb[1], pal.mainMidRgb[2]));
        baseGrad.addColorStop(0.75, rgbStr(pal.valleyRgb[0], pal.valleyRgb[1], pal.valleyRgb[2]));
        baseGrad.addColorStop(1, pal.skyBot);
        ctx.fillStyle = baseGrad;
        ctx.fill();

        ctx.clip();
        for (let ix = 0; ix < cols - 1; ix++) {
          const avgSlope = (pts[ix].slopeX + pts[ix + 1].slopeX) * 0.5;
          const avgNorm = (pts[ix].norm + pts[ix + 1].norm) * 0.5;
          const lit = slopeLight(avgSlope, cam.yaw, pts[ix].grain);
          // 阳坡明亮、阴坡沉稳，高峰阳坡添一丝极克制的月光/主色冷辉
          let col = lit >= 0.5
            ? mixRgb(pal.mainMidRgb, pal.mainLitRgb, (lit - 0.5) * 2)
            : mixRgb(pal.mainShadowRgb, pal.mainMidRgb, lit * 2);
          const peakTint = smoothstep(0.62, 1.0, avgNorm) * smoothstep(0.45, 0.95, lit) * (pal.isDark ? 0.16 : 0.10);
          if (peakTint > 0.005) {
            col = mixRgb(col, pal.accentRgb, peakTint);
          }
          const c0 = crest[ix], c1 = crest[ix + 1];
          const s0 = skirt[ix], s1 = skirt[ix + 1];
          ctx.fillStyle = rgbStr(col[0], col[1], col[2]);
          ctx.beginPath();
          ctx.moveTo(c0.sx - 0.6, c0.sy);
          ctx.lineTo(c1.sx + 0.6, c1.sy);
          ctx.lineTo(s1.sx + 0.6, Math.max(s1.sy + 24, height));
          ctx.lineTo(s0.sx - 0.6, Math.max(s0.sy + 24, height));
          ctx.closePath();
          ctx.fill();
        }

        // 单次谷底阴影/晨雾垂直融合，赋予平滑厚重的山体体量（避免碎块感）
        const slopeFade = ctx.createLinearGradient(0, minSy, 0, height);
        slopeFade.addColorStop(0, rgbStr(pal.valleyRgb[0], pal.valleyRgb[1], pal.valleyRgb[2], 0.0));
        slopeFade.addColorStop(0.54, rgbStr(pal.valleyRgb[0], pal.valleyRgb[1], pal.valleyRgb[2], 0.24));
        slopeFade.addColorStop(0.88, rgbStr(pal.valleyRgb[0], pal.valleyRgb[1], pal.valleyRgb[2], 0.78));
        slopeFade.addColorStop(1, rgbStr(pal.surfaceRgb[0], pal.surfaceRgb[1], pal.surfaceRgb[2], 0.96));
        ctx.fillStyle = slopeFade;
        ctx.fillRect(0, minSy, width, height - minSy);

        // 两条极细等高线肋纹（瑞士地形图质感，零噪点干扰）
        if (gridData.hasSignal) {
          ctx.strokeStyle = pal.contourStroke;
          ctx.lineWidth = 0.85;
          [0.32, 0.60].forEach(frac => {
            ctx.beginPath();
            for (let ix = 0; ix < cols; ix++) {
              const cx = lerp(crest[ix].sx, skirt[ix].sx, frac);
              const cy = lerp(crest[ix].sy, skirt[ix].sy, frac);
              if (ix === 0) ctx.moveTo(cx, cy);
              else ctx.lineTo(cx, cy);
            }
            ctx.stroke();
          });
        }
      } else {
        // 前景低缓丘陵，柔和收束画面底部
        const fRgb = layer.role === 'fore-mid' ? pal.foreMidRgb : pal.foreRgb;
        const fGrad = ctx.createLinearGradient(0, minSy, 0, height);
        fGrad.addColorStop(0, rgbStr(fRgb[0], fRgb[1], fRgb[2], layer.role === 'fore-mid' ? 0.92 : 0.96));
        fGrad.addColorStop(1, pal.skyBot);
        ctx.fillStyle = fGrad;
        ctx.fill();
      }
      ctx.restore();

      // B. 清晰山脊轮廓线（主山脊重点强化，远山柔和雾化）
      ctx.save();
      ctx.beginPath();
      traceSmoothRidge(ctx, crest);
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      if (layer.role === 'main') {
        // 极克制微辉底层 + 锐利主山脊轮廓线，一眼读懂每日用量起伏
        ctx.strokeStyle = pal.mainCrestGlow;
        ctx.lineWidth = 4.0;
        ctx.stroke();

        ctx.beginPath();
        traceSmoothRidge(ctx, crest);
        ctx.strokeStyle = pal.mainCrestStroke;
        ctx.lineWidth = 1.8;
        ctx.stroke();
      } else if (layer.role === 'mid-back') {
        ctx.strokeStyle = pal.secondaryCrestStroke;
        ctx.lineWidth = 1.0;
        ctx.stroke();
      } else if (layer.role === 'far') {
        ctx.strokeStyle = pal.farCrestStroke;
        ctx.lineWidth = 0.85;
        ctx.stroke();
      }
      ctx.restore();

      // C. 远山与次山脊之间铺一层薄雾（保留远山空气透视雾化）
      if (layer.role === 'far' || layer.role === 'mid-back') {
        const mistTop = Math.max(0, minSy - 10);
        const mistBot = Math.min(height, maxSy + 48);
        if (mistBot > mistTop) {
          const mist = ctx.createLinearGradient(0, mistTop, 0, mistBot);
          const alpha = layer.role === 'far' ? (pal.isDark ? 0.34 : 0.42) : (pal.isDark ? 0.22 : 0.28);
          mist.addColorStop(0, rgbStr(pal.fogRgb[0], pal.fogRgb[1], pal.fogRgb[2], 0));
          mist.addColorStop(0.7, rgbStr(pal.fogRgb[0], pal.fogRgb[1], pal.fogRgb[2], alpha));
          mist.addColorStop(1, rgbStr(pal.fogRgb[0], pal.fogRgb[1], pal.fogRgb[2], 0));
          ctx.fillStyle = mist;
          ctx.fillRect(0, mistTop, width, mistBot - mistTop);
        }
      }
    }

    // 4. 底部柔和过渡回卡片表面 + 左右起止日期刻度
    const footH = 34;
    const footFade = ctx.createLinearGradient(0, height - footH, 0, height);
    footFade.addColorStop(0, rgbStr(pal.surfaceRgb[0], pal.surfaceRgb[1], pal.surfaceRgb[2], 0));
    footFade.addColorStop(1, rgbStr(pal.surfaceRgb[0], pal.surfaceRgb[1], pal.surfaceRgb[2], 0.96));
    ctx.fillStyle = footFade;
    ctx.fillRect(0, height - footH, width, footH);

    if (opts.spanLabels && opts.spanLabels.start) {
      ctx.save();
      ctx.font = '11px -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif';
      ctx.fillStyle = pal.textTertiary;
      ctx.textBaseline = 'bottom';
      ctx.textAlign = 'left';
      ctx.fillText(opts.spanLabels.start, 10, height - 6);
      if (opts.spanLabels.end && opts.spanLabels.end !== opts.spanLabels.start) {
        ctx.textAlign = 'right';
        ctx.fillText(opts.spanLabels.end, width - 10, height - 6);
      }
      ctx.restore();
    }

    // 5. 峰值日标注（未悬停其他日期且生长动画基本完成时展示）
    let peakPoint = null;
    if (gridData.peak && gridData.hasSignal && mainCrestPts.length) {
      peakPoint = getDayPoint(gridData.peak.index, gridData.seriesLength, mainCrestPts);
      const showPin = opts.showPeakPin !== false && opts.activeIdx === null && progress >= 0.85 && opts.peakLabel;
      if (showPin && peakPoint) {
        drawSummitPin(ctx, width, peakPoint.sx, peakPoint.sy, opts.peakLabel, pal);
      }
    }

    // 6. 悬停 / 键盘单日山脊截面高亮
    let activePoint = null;
    if (
      opts.activeIdx !== null &&
      opts.activeIdx !== undefined &&
      gridData.seriesLength > 0 &&
      mainCrestPts.length
    ) {
      activePoint = getDayPoint(opts.activeIdx, gridData.seriesLength, mainCrestPts);
      if (activePoint) {
        const colIdx = clamp(Math.round(activePoint.colF), 0, cols - 1);
        const skPt = mainSkirtPts[colIdx] || { sx: activePoint.sx, sy: height - 18 };
        ctx.save();
        // 沿该日坡面的极细系统蓝海拔剖面线
        const ribGrad = ctx.createLinearGradient(activePoint.sx, activePoint.sy, skPt.sx, skPt.sy);
        ribGrad.addColorStop(0, pal.accent);
        ribGrad.addColorStop(1, rgbStr(pal.accentRgb[0], pal.accentRgb[1], pal.accentRgb[2], 0.08));
        ctx.strokeStyle = ribGrad;
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(activePoint.sx, activePoint.sy);
        ctx.lineTo(skPt.sx, Math.min(height - 10, skPt.sy));
        ctx.stroke();

        // 山脊顶点高亮圆点
        ctx.beginPath();
        ctx.arc(activePoint.sx, activePoint.sy, 5, 0, Math.PI * 2);
        ctx.fillStyle = pal.accent;
        ctx.fill();
        ctx.lineWidth = 2;
        ctx.strokeStyle = pal.surface;
        ctx.stroke();
        ctx.restore();
      }
    }

    return { mainCrestPts, peakPoint, activePoint };
  }

  global.TerrainCore = Object.freeze({
    DEFAULT_CAMERA,
    CAMERA_LIMITS,
    clampCamera,
    extractSeriesValues,
    findPeak,
    resampleProfile,
    buildElevationGrid,
    projectPoint,
    resolveThemePalette,
    getDayPoint,
    nearestDayIndex,
    renderTerrain,
  });
})(globalThis);
