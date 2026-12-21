(function () {
    const NS = "http://www.w3.org/2000/svg";
    const LEFT = 80, RIGHT = 304, TOP = 18, BOTTOM = 242;
    const GREEN = "#00aa00", BLUE = "#4477cc", RED = "#e63946";

    function element(name, attributes = {}) {
        const node = document.createElementNS(NS, name);
        for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
        return node;
    }

    function add(parent, name, attributes = {}) {
        const node = element(name, attributes);
        parent.appendChild(node);
        return node;
    }

    function text(parent, value, attributes) {
        const node = add(parent, "text", attributes);
        node.textContent = value;
        return node;
    }

    function path(points, close = false) {
        let drawing = false;
        const commands = [];
        for (const [x, y] of points) {
            if (!Number.isFinite(x) || !Number.isFinite(y)) {
                drawing = false;
            } else {
                commands.push(`${drawing ? "L" : "M"} ${x.toFixed(5)} ${y.toFixed(5)}`);
                drawing = true;
            }
        }
        if (close && drawing) commands.push("Z");
        return commands.join(" ");
    }

    function swr(real, imag) {
        const magnitude = Math.hypot(real, imag);
        return magnitude < 1 ? (1 + magnitude) / (1 - magnitude) : Infinity;
    }

    function modelAt(model, frequency) {
        const angle = model.theta + 2 * Math.atan(2 * (frequency - model.fres) / model.bloaded);
        const real = model.center[0] + model.radius * Math.cos(angle);
        const imag = model.center[1] + model.radius * Math.sin(angle);
        return [real, imag, swr(real, imag)];
    }

    function mhz(frequency) {
        return (frequency / 1e6).toFixed(7).replace(/0+$/, "").replace(/\.$/, ".0");
    }

    function bandwidth(value) {
        return (value / 1000).toFixed(1).replace(/\.0$/, "");
    }

    function samples(start, end, count) {
        return Array.from({length: count}, (_, i) => start + (end - start) * i / (count - 1));
    }

    function equalCalibrations(first, second) {
        if (!first || first.length !== second.length) return false;
        return first.every((calibration, index) => {
            const other = second[index];
            return calibration.name === other.name
                && calibration.points.length === other.points.length
                && calibration.points.every((point, i) =>
                    point.length === other.points[i].length
                    && point.every((value, j) => value === other.points[i][j]));
        });
    }

    function validate(data) {
        if (!Array.isArray(data.points) || data.points.length === 1
            || (data.model && data.points.length < 4)) {
            throw new Error("Invalid number of measurements");
        }
        for (let i = 0; i < data.points.length; i++) {
            const point = data.points[i];
            if (!Array.isArray(point) || point.length !== 4
                || !Number.isFinite(point[0]) || point[0] <= 0
                || (point[1] !== null && !Number.isFinite(point[1]))
                || (point[2] !== null && !Number.isFinite(point[2]))
                || (point[3] !== null && !Number.isFinite(point[3]))
                || (i && point[0] <= data.points[i - 1][0])) {
                throw new Error("Invalid measurement points");
            }
        }
        if (data.frequencyRange && (!Array.isArray(data.frequencyRange)
            || data.frequencyRange.length !== 2
            || !data.frequencyRange.every(Number.isFinite)
            || data.frequencyRange[0] <= 0 || data.frequencyRange[0] >= data.frequencyRange[1])) {
            throw new Error("Invalid frequency range");
        }
        if (data.calibrations && !Array.isArray(data.calibrations)) {
            throw new Error("Invalid calibrations");
        }
        for (const calibration of data.calibrations || []) {
            if (!Array.isArray(calibration.points)) throw new Error("Invalid calibration");
            for (let i = 0; i < calibration.points.length; i++) {
                const point = calibration.points[i];
                if (!Array.isArray(point) || point.length !== 2
                    || !Number.isFinite(point[0]) || point[0] <= 0
                    || (point[1] !== null && !Number.isFinite(point[1]))
                    || (i && point[0] <= calibration.points[i - 1][0])) {
                    throw new Error("Invalid calibration points");
                }
            }
        }
        if (data.model) {
            const m = data.model;
            if (!Array.isArray(m.center) || m.center.length !== 2
                || ![...m.center, m.radius, m.theta, m.fres, m.bloaded, m.bint].every(Number.isFinite)
                || m.radius <= 0 || m.bloaded <= 0 || m.bint <= 0) {
                throw new Error("Invalid resonance model");
            }
        }
    }

    function createSWRChart(container, options = {}) {
        const svg = add(container, "svg", {
            viewBox: "5 0 300 285", role: "img",
            "aria-label": "SWR chart",
        });
        const defs = add(svg, "defs");
        const clipId = `swr-chart-clip-${createSWRChart.nextId++}`;
        const clip = add(defs, "clipPath", {id: clipId});
        add(clip, "rect", {x: LEFT, y: TOP, width: RIGHT - LEFT, height: BOTTOM - TOP});
        add(svg, "rect", {
            x: LEFT, y: TOP, width: RIGHT - LEFT, height: BOTTOM - TOP,
            fill: "white", "pointer-events": "none",
        });
        const grid = add(svg, "g", {fill: "none", stroke: "black", "stroke-width": "0.6"});
        const labels = add(svg, "g", {
            fill: "black", "font-family": "DejaVu Sans, sans-serif", "font-size": "15",
        });
        for (let value = 1; value <= 6; value++) {
            const y = BOTTOM - (value - 1) * (BOTTOM - TOP) / 5;
            add(grid, "path", {d: `M ${LEFT} ${y} L ${RIGHT} ${y}`});
            text(labels, String(value), {x: LEFT - 8, y: y + 5, "text-anchor": "end"});
        }
        add(grid, "path", {d: `M ${LEFT} ${TOP} V ${BOTTOM} H ${RIGHT} V ${TOP} Z`});
        text(labels, "SWR", {x: LEFT - 27, y: TOP + 5, "text-anchor": "end"});
        text(labels, "MHz", {x: LEFT - 8, y: BOTTOM + 31, "text-anchor": "end"});
        const firstFrequency = text(labels, "", {x: LEFT, y: BOTTOM + 31});
        const lastFrequency = text(labels, "", {x: RIGHT, y: BOTTOM + 31, "text-anchor": "end"});
        const plotted = add(svg, "g", {"clip-path": `url(#${clipId})`});
        const greenFill = add(plotted, "path", {fill: GREEN, opacity: "0.15"});
        const blueFill = add(plotted, "path", {fill: BLUE, opacity: "0.15"});
        const calibrationLayer = add(plotted, "g", {"data-layer": "swr-calibrations"});
        const liveLine = add(plotted, "path", {fill: "none", stroke: RED, "stroke-width": "1"});
        const modelLine = add(plotted, "path", {fill: "none", stroke: GREEN, "stroke-width": "2"});
        const bandwidthLine = add(plotted, "path", {
            fill: "none", stroke: BLUE, "stroke-width": "2", "stroke-linecap": "round",
        });
        const pointsLayer = add(plotted, "g");
        const hoverLine = add(plotted, "path", {
            fill: "none", stroke: "transparent", "stroke-width": "20",
            "pointer-events": "stroke", "data-hit": "model",
        });
        const hits = add(plotted, "g");
        const loadedLabel = text(svg, "", {
            ...(options.main ? {id: "resonance-loaded-bandwidth"} : {}),
            x: LEFT + 6, y: BOTTOM - 33, fill: GREEN, "font-size": "15",
            "font-family": "DejaVu Sans, sans-serif",
        });
        const intrinsicLabel = text(svg, "", {
            ...(options.main ? {id: "resonance-bandwidth"} : {}),
            x: RIGHT - 6, y: BOTTOM - 33, fill: BLUE, "font-size": "15",
            "font-family": "DejaVu Sans, sans-serif", "text-anchor": "end",
        });
        const tooltip = add(svg, "g", {visibility: "hidden", "pointer-events": "none"});
        const tipBackground = add(tooltip, "rect", {
            fill: "white", stroke: "#555", rx: "3",
        });
        const tipLines = [1, 2, 3].map(i => text(tooltip, "", {
            x: "5", y: String(i * 14), fill: "black",
            "font-family": "sans-serif", "font-size": "11",
        }));
        const linkedMarker = add(svg, "circle", {
            r: "5", fill: "none", stroke: "black", "stroke-width": "1.5",
            visibility: "hidden", "pointer-events": "none",
        });
        let current = null;
        let currentMinimum = null, currentMaximum = null;
        let currentSegments = [];
        let xScale, yScale;

        function setMultiline(node, subscript, value, loaded = false) {
            node.replaceChildren();
            const line1 = add(node, "tspan", {x: node.getAttribute("x"), dy: "0"});
            add(line1, "tspan", {"font-style": "italic"}).textContent = "B";
            add(line1, "tspan", {"baseline-shift": "sub", "font-size": "9"}).textContent = subscript;
            if (loaded) add(line1, "tspan", {"font-size": "8"}).textContent = " (loaded)";
            const line2 = add(node, "tspan", {x: node.getAttribute("x"), dy: "22"});
            line2.textContent = `${bandwidth(value)} kHz`;
        }

        function update(data) {
            validate(data);
            const calibrations = data.calibrations || [];
            const frequencies = data.points.map(point => point[0]);
            if (data.frequencyRange) frequencies.push(...data.frequencyRange);
            for (const calibration of calibrations) {
                for (const point of calibration.points) frequencies.push(point[0]);
            }
            if (data.model) {
                frequencies.push(data.model.fres - data.model.bloaded / 2);
                frequencies.push(data.model.fres + data.model.bloaded / 2);
                frequencies.push(data.model.fres - data.model.bint / 2);
                frequencies.push(data.model.fres + data.model.bint / 2);
            }
            const minimum = frequencies.length ? frequencies.reduce((a, b) => Math.min(a, b)) : 100_000;
            const maximum = frequencies.length ? frequencies.reduce((a, b) => Math.max(a, b)) : 100_000_000;
            if (!Number.isFinite(minimum) || !Number.isFinite(maximum) || minimum >= maximum) {
                throw new Error("Invalid frequency range");
            }
            const updateCalibrations = !current
                || currentMinimum !== minimum || currentMaximum !== maximum
                || !equalCalibrations(current.calibrations || [], calibrations);
            xScale = f => LEFT + (f - minimum) * (RIGHT - LEFT) / (maximum - minimum);
            yScale = value => BOTTOM - (value - 1) * (BOTTOM - TOP) / 5;
            firstFrequency.textContent = mhz(minimum);
            lastFrequency.textContent = mhz(maximum);
            tooltip.setAttribute("visibility", "hidden");
            linkedMarker.setAttribute("visibility", "hidden");
            current = data;
            currentMinimum = minimum;
            currentMaximum = maximum;
            currentSegments = [];
            pointsLayer.replaceChildren();
            hits.replaceChildren();
            if (updateCalibrations) {
                calibrationLayer.replaceChildren();
                for (const calibration of calibrations) {
                    const vertices = calibration.points.map(([f, value]) => [
                        xScale(f), value === null ? NaN : yScale(value),
                    ]);
                    add(calibrationLayer, "path", {
                        d: path(vertices), fill: "none", stroke: "#808080", "stroke-width": "2",
                    });
                    for (const [x, y] of vertices) {
                        if (Number.isFinite(y)) add(calibrationLayer, "circle", {
                            cx: x, cy: y, r: "2.25", fill: "#808080",
                        });
                    }
                }
            }
            const vertices = data.points.map(([f, , , value]) => [
                xScale(f), value === null ? NaN : yScale(
                    data.model ? Math.min(6, Math.max(1, value)) : value
                ),
            ]);
            liveLine.setAttribute("d", data.model ? "" : path(vertices));
            for (const [i, [x, y]] of vertices.entries()) {
                if (!Number.isFinite(y)) continue;
                add(pointsLayer, "circle", {cx: x, cy: y, r: "1.5", fill: "black"});
                if (data.model) add(hits, "circle", {
                    cx: x, cy: y, r: "8", fill: "transparent",
                    "pointer-events": "all", "data-hit": "point", "data-index": i,
                });
            }
            if (!data.model) {
                for (const node of [greenFill, blueFill, modelLine, bandwidthLine, hoverLine]) {
                    node.setAttribute("d", "");
                }
                loadedLabel.textContent = "";
                intrinsicLabel.textContent = "";
                return;
            }
            const m = data.model;
            const curve = samples(data.points[0][0], data.points.at(-1)[0], 500).map(f => {
                const value = modelAt(m, f)[2];
                return [xScale(f), yScale(Math.min(10, value)), f];
            });
            const curvePath = path(curve);
            modelLine.setAttribute("d", curvePath);
            hoverLine.setAttribute("d", curvePath);
            currentSegments = curve;
            const intrinsicF = [m.fres - m.bint / 2, m.fres + m.bint / 2];
            const loadedF = [m.fres - m.bloaded / 2, m.fres + m.bloaded / 2];
            const intrinsicValues = intrinsicF.map(f => Math.min(10, modelAt(m, f)[2]));
            const loadedValues = loadedF.map(f => Math.min(10, modelAt(m, f)[2]));
            const intrinsicLevel = (intrinsicValues[0] + intrinsicValues[1]) / 2;
            const loadedLevel = (loadedValues[0] + loadedValues[1]) / 2;
            bandwidthLine.setAttribute("d", path(intrinsicF.map((f, i) => [
                xScale(f), yScale(intrinsicValues[i]),
            ])));
            const fillFrequencies = [...samples(loadedF[0], loadedF[1], 500),
                ...intrinsicF, m.fres].sort((a, b) => a - b);
            const fill = fillFrequencies.map(f => [f, Math.min(10, modelAt(m, f)[2])]);
            greenFill.setAttribute("d", path([
                ...fill.map(([f, value]) => [xScale(f), yScale(Math.max(value, intrinsicLevel))]),
                ...fill.slice().reverse().map(([f]) => [xScale(f), yScale(loadedLevel)]),
            ], true));
            const inside = fill.filter(([f]) => f >= intrinsicF[0] && f <= intrinsicF[1]);
            blueFill.setAttribute("d", path([
                ...inside.map(([f, value]) => [xScale(f), yScale(value)]),
                ...inside.slice().reverse().map(([f]) => [xScale(f), yScale(intrinsicLevel)]),
            ], true));
            setMultiline(loadedLabel, "3dB", m.bloaded, true);
            setMultiline(intrinsicLabel, "int", m.bint);
        }

        function hide() {
            tooltip.setAttribute("visibility", "hidden");
            linkedMarker.setAttribute("visibility", "hidden");
        }

        function show(lines, x, y) {
            for (let i = 0; i < tipLines.length; i++) tipLines[i].textContent = lines[i] || "";
            tooltip.setAttribute("visibility", "visible");
            const width = Math.max(...tipLines.slice(0, lines.length).map(node => node.getBBox().width)) + 10;
            const height = 14 * lines.length + 6;
            tipBackground.setAttribute("width", width);
            tipBackground.setAttribute("height", height);
            tooltip.setAttribute("transform", `translate(${Math.max(5, Math.min(x + 10, 305 - width))} ${Math.max(0, Math.min(y + 10, 285 - height))})`);
        }

        function showLinked(detail) {
            if (!current || !current.model || detail.frequency < current.points[0][0]
                || detail.frequency > current.points.at(-1)[0]) {
                hide();
                return;
            }
            const value = detail.measured === null ? detail.modelSWR : detail.measured;
            if (!Number.isFinite(value) || value < 1 || value > 6) {
                hide();
                return;
            }
            const x = xScale(detail.frequency), y = yScale(value);
            if (x < LEFT || x > RIGHT) {
                hide();
                return;
            }
            linkedMarker.setAttribute("cx", x);
            linkedMarker.setAttribute("cy", y);
            linkedMarker.setAttribute("visibility", "visible");
            const lines = detail.measured === null
                ? [`Model: ${(detail.frequency / 1e6).toFixed(6)} MHz`, `SWR = ${detail.modelSWR.toFixed(2)}`]
                : [`f = ${(detail.frequency / 1e6).toFixed(6)} MHz`,
                    `Measured SWR = ${Number.isFinite(detail.measured) ? detail.measured.toFixed(2) : "undefined"}`,
                    `Model SWR = ${Number.isFinite(detail.modelSWR) ? detail.modelSWR.toFixed(2) : "∞"}`];
            show(lines, x, y);
        }

        svg.addEventListener("pointerleave", () => {
            hide();
            svg.dispatchEvent(new CustomEvent("swr-leave"));
        });
        svg.addEventListener("pointermove", event => {
            const hit = event.target.closest("[data-hit]");
            if (!hit || !current || !current.model) {
                hide();
                svg.dispatchEvent(new CustomEvent("swr-leave"));
                return;
            }
            const point = svg.createSVGPoint();
            point.x = event.clientX;
            point.y = event.clientY;
            const cursor = point.matrixTransform(svg.getScreenCTM().inverse());
            let frequency, lines, detail;
            if (hit.dataset.hit === "point") {
                const sample = current.points[Number(hit.dataset.index)];
                frequency = sample[0];
                const modelValue = modelAt(current.model, frequency)[2];
                const measured = swr(sample[1], sample[2]);
                const modelGamma = modelAt(current.model, frequency);
                detail = {frequency, real: sample[1], imag: sample[2],
                    modelReal: modelGamma[0], modelImag: modelGamma[1],
                    measured, modelSWR: modelValue};
                lines = [`f = ${(frequency / 1e6).toFixed(6)} MHz`,
                    `Measured SWR = ${Number.isFinite(measured) ? measured.toFixed(2) : "undefined"}`,
                    `Model SWR = ${Number.isFinite(modelValue) ? modelValue.toFixed(2) : "∞"}`];
            } else {
                let best = Infinity;
                for (let i = 1; i < currentSegments.length; i++) {
                    const a = currentSegments[i - 1], b = currentSegments[i];
                    const dx = b[0] - a[0], dy = b[1] - a[1];
                    let first = 0, last = 1;
                    for (const [p, q] of [
                        [-dx, a[0] - LEFT], [dx, RIGHT - a[0]],
                        [-dy, a[1] - TOP], [dy, BOTTOM - a[1]],
                    ]) {
                        if (p === 0 && q < 0) first = Infinity;
                        else if (p < 0) first = Math.max(first, q / p);
                        else if (p > 0) last = Math.min(last, q / p);
                    }
                    if (first > last) continue;
                    const length = dx * dx + dy * dy;
                    const t = length ? Math.max(first, Math.min(last,
                        ((cursor.x - a[0]) * dx + (cursor.y - a[1]) * dy) / length)) : first;
                    const x = a[0] + t * dx, y = a[1] + t * dy;
                    const distance = Math.hypot(cursor.x - x, cursor.y - y);
                    if (distance < best) {
                        best = distance;
                        frequency = a[2] + t * (b[2] - a[2]);
                    }
                }
                if (frequency === undefined) {
                    tooltip.setAttribute("visibility", "hidden");
                    return;
                }
                const value = modelAt(current.model, frequency)[2];
                const gamma = modelAt(current.model, frequency);
                detail = {frequency, real: gamma[0], imag: gamma[1],
                    modelReal: gamma[0], modelImag: gamma[1], measured: null, modelSWR: value};
                lines = [`Model: ${(frequency / 1e6).toFixed(6)} MHz`,
                    `SWR = ${Number.isFinite(value) ? value.toFixed(2) : "∞"}`];
            }
            show(lines, cursor.x, cursor.y);
            svg.dispatchEvent(new CustomEvent("swr-hover", {detail}));
        });
        return {svg, update, showLinked, hide};
    }
    createSWRChart.nextId = 0;
    createSWRChart.equalCalibrations = equalCalibrations;
    window.createSWRChart = createSWRChart;
})();
