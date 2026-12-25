(function () {
    const NS = "http://www.w3.org/2000/svg";
    const GREEN = "#00aa00", BLUE = "#4477cc", RED = "#e63946";
    const CX = 170, CY = 150, SCALE = 105, LIMIT = 1.05;

    function add(parent, name, attributes = {}) {
        const node = document.createElementNS(NS, name);
        for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
        parent.appendChild(node);
        return node;
    }

    function label(parent, value, attributes) {
        const node = add(parent, "text", attributes);
        node.textContent = value;
        return node;
    }

    function position(real, imag) {
        return [CX + SCALE * real, CY - SCALE * imag];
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

    function series(start, end, count) {
        return Array.from({length: count}, (_, i) => start + (end - start) * i / (count - 1));
    }

    function gamma(resistance, reactance) {
        const denominator = (resistance + 1) ** 2 + reactance ** 2;
        return [(resistance ** 2 + reactance ** 2 - 1) / denominator,
            2 * reactance / denominator];
    }

    function modelAt(model, frequency) {
        const angle = model.theta + 2 * Math.atan(2 * (frequency - model.fres) / model.bloaded);
        const real = model.center[0] + model.radius * Math.cos(angle);
        const imag = model.center[1] + model.radius * Math.sin(angle);
        const magnitude = Math.hypot(real, imag);
        return [real, imag, magnitude < 1 ? (1 + magnitude) / (1 - magnitude) : Infinity];
    }

    function impedance(real, imag) {
        const denominator = (1 - real) ** 2 + imag ** 2;
        if (denominator < 1e-20) return "∞ Ω";
        const resistance = 50 * (1 - real ** 2 - imag ** 2) / denominator;
        const reactance = 100 * imag / denominator;
        return `${resistance.toFixed(1)} ${reactance < 0 ? "−" : "+"} j${Math.abs(reactance).toFixed(1)} Ω`;
    }

    let chartSequence = 0;

    function createSmith(container, main) {
        const svg = add(container, "svg", {
            viewBox: "35 20 270 284", role: "img", "aria-label": "Smith chart",
        });
        svg.style.width = "55%";
        svg.style.height = "auto";
        const clipId = `live-smith-clip-${chartSequence++}`;
        const clip = add(add(svg, "defs"), "clipPath", {id: clipId});
        add(clip, "rect", {
            x: CX - LIMIT * SCALE, y: CY - LIMIT * SCALE,
            width: 2 * LIMIT * SCALE, height: 2 * LIMIT * SCALE,
        });
        const plot = add(svg, "g", {"clip-path": `url(#${clipId})`});
        add(plot, "rect", {
            x: CX - LIMIT * SCALE, y: CY - LIMIT * SCALE,
            width: 2 * LIMIT * SCALE, height: 2 * LIMIT * SCALE,
            fill: "white", "pointer-events": "none",
        });
        const loadedFill = add(plot, "path", {fill: GREEN, opacity: ".15"});
        const intrinsicFill = add(plot, "path", {fill: BLUE, opacity: ".15"});
        const park = add(plot, "circle", {
            cx: CX, cy: CY, r: SCALE * 0.2, fill: "#808080", opacity: ".35",
            visibility: "hidden", ...(main ? {id: "park-swr-area"} : {}),
        });
        const grid = add(plot, "g", {fill: "none", stroke: "black", "stroke-width": ".6"});
        const xValues = series(-100, 100, 4096);
        const rValues = series(0, 100, 4096);
        for (const resistance of [0, .2, .5, 1, 2, 5]) {
            add(grid, "path", {d: path(xValues.map(x => position(...gamma(resistance, x))))});
        }
        for (const reactance of [.25, .5, 1, 2]) {
            for (const sign of [1, -1]) {
                add(grid, "path", {d: path(rValues.map(r => position(...gamma(r, sign * reactance))))});
            }
        }
        add(grid, "path", {
            d: path([position(-1, 0), position(1, 0)]), "stroke-width": ".8",
        });
        const calibrations = add(plot, "g", {"data-layer": "smith-calibrations"});
        const circle = add(plot, "path", {fill: "none", stroke: GREEN, "stroke-width": "2"});
        const bandwidth = add(plot, "path", {
            fill: "none", stroke: BLUE, "stroke-width": "2", "stroke-linecap": "round",
        });
        const live = add(plot, "path", {fill: "none", stroke: RED, "stroke-width": "1"});
        const points = add(plot, "g");
        const labels = add(svg, "g", {
            "font-family": "DejaVu Sans, sans-serif", "font-size": "15", fill: "black",
            "pointer-events": "none",
        });
        label(labels, "Z₀=50 Ω", {x: 43, y: 297});
        const resistanceLabelStyle = "paint-order:stroke;stroke:white;stroke-width:3";
        for (const resistance of [0, .2, .5, 1, 2, 5]) {
            const x = resistance === 0 ? -1.045 : (resistance - 1) / (resistance + 1);
            const [px, py] = position(x, .03);
            label(labels, String(resistance), {
                x: px, y: py, "text-anchor": "middle",
                style: resistanceLabelStyle,
            });
        }
        const [infinityX, infinityY] = position((1_000_000 - 1) / (1_000_000 + 1), .03);
        label(labels, "∞", {
            x: infinityX, y: infinityY, "text-anchor": "middle", style: resistanceLabelStyle,
        });
        for (const reactance of [.25, .5, 1, 2]) {
            for (const sign of [1, -1]) {
                const [real, imag] = gamma(0, sign * reactance);
                const [x, y] = position(real * 1.1, imag * 1.1);
                let angle = Math.atan2(imag, real) * 180 / Math.PI - 90;
                while (angle > 90) angle -= 180;
                while (angle < -90) angle += 180;
                label(labels, `${sign > 0 ? "+" : "-"}j${reactance}`, {
                    x, y, "text-anchor": "middle", "dominant-baseline": "central",
                    transform: `rotate(${-angle} ${x} ${y})`,
                });
            }
        }
        const parkLabel = add(svg, "g", {visibility: "hidden"});
        label(parkLabel, "park_scan", {x: CX, y: CY + SCALE * .2 + 19, "text-anchor": "middle"});
        const help = add(parkLabel, "a", {
            ...(main ? {id: "park_scan_help"} : {}), href: "./description.html#park_scan",
            target: "magloop_vna_description", "aria-label": "Help for park scan (opens in a separate tab)",
        });
        label(help, "?", {x: CX + 43, y: CY + SCALE * .2 + 19, "font-size": "11"});
        label(parkLabel, "avoid VNA interference", {
            x: CX, y: CY + SCALE * .2 + 36, "text-anchor": "middle", "font-size": "10",
        });
        label(parkLabel, "while receiving", {
            x: CX, y: CY + SCALE * .2 + 48, "text-anchor": "middle", "font-size": "10",
        });
        const hover = add(plot, "path", {
            fill: "none", stroke: "transparent", "stroke-width": "24",
            "pointer-events": "stroke", "data-smith-hit": "model",
        });
        const hitPoints = add(plot, "g");
        const marker = add(svg, "circle", {
            r: "5", fill: "none", stroke: "black", "stroke-width": "1.5",
            visibility: "hidden", "pointer-events": "none",
        });
        const tooltip = add(svg, "g", {visibility: "hidden", "pointer-events": "none"});
        const background = add(tooltip, "rect", {fill: "white", stroke: "#555", rx: "3"});
        const tipLines = [1, 2, 3].map(i => label(tooltip, "", {
            x: 5, y: i * 14, fill: "black", "font-family": "sans-serif", "font-size": "11",
        }));
        let current = null;

        function hide() {
            marker.setAttribute("visibility", "hidden");
            tooltip.setAttribute("visibility", "hidden");
        }

        function show(detail, x, y, linked) {
            if (!current || !current.model || !Number.isFinite(detail.real)
                || !Number.isFinite(detail.imag)
                || detail.real < -LIMIT || detail.real > LIMIT
                || detail.imag < -LIMIT || detail.imag > LIMIT
                || (linked && (detail.frequency < current.points[0][0]
                    || detail.frequency > current.points.at(-1)[0]))) {
                hide();
                return;
            }
            const [mx, my] = position(detail.real, detail.imag);
            marker.setAttribute("cx", mx);
            marker.setAttribute("cy", my);
            marker.setAttribute("visibility", "visible");
            const measured = detail.measured !== null;
            const extrapolated = detail.frequency < current.points[0][0]
                || detail.frequency > current.points.at(-1)[0];
            const lines = measured
                ? [`f = ${(detail.frequency / 1e6).toFixed(6)} MHz`,
                    `Measured Z (rotated) = ${impedance(detail.real, detail.imag)}`,
                    `Model Z (rotated) = ${impedance(detail.modelReal, detail.modelImag)}`]
                : [`Model${extrapolated ? " (extrapolated)" : ""}: ${(detail.frequency / 1e6).toFixed(6)} MHz`,
                    `Z (rotated) = ${impedance(detail.real, detail.imag)}`];
            for (let i = 0; i < tipLines.length; i++) tipLines[i].textContent = lines[i] || "";
            tooltip.setAttribute("visibility", "visible");
            const width = Math.max(...tipLines.slice(0, lines.length).map(node => node.getBBox().width)) + 10;
            const height = 14 * lines.length + 6;
            background.setAttribute("width", width);
            background.setAttribute("height", height);
            tooltip.setAttribute("transform", `translate(${Math.max(35, Math.min(x + 10, 305 - width))} ${Math.max(20, Math.min(y + 10, 304 - height))})`);
        }

        function update(data) {
            const updateCalibrations = !current || !window.createSWRChart.equalCalibrations(
                current.calibrations, data.calibrations
            );
            current = data;
            hide();
            park.setAttribute("visibility", data.park ? "visible" : "hidden");
            parkLabel.setAttribute("visibility", data.park ? "visible" : "hidden");
            if (updateCalibrations) {
                calibrations.replaceChildren();
                for (const calibration of data.calibrations) {
                    const vertices = calibration.points.map(([, real, imag]) =>
                        real === null || imag === null ? [NaN, NaN] : position(real, imag));
                    add(calibrations, "path", {
                        d: path(vertices), fill: "none", stroke: "#808080", "stroke-width": "2",
                    });
                    for (const [x, y] of vertices) if (Number.isFinite(x) && Number.isFinite(y)) {
                        add(calibrations, "circle", {cx: x, cy: y, r: "2.25", fill: "#808080"});
                    }
                    if (vertices.length && vertices[0].every(Number.isFinite)) {
                        add(calibrations, "circle", {
                            cx: vertices[0][0], cy: vertices[0][1], r: "4.5",
                            fill: "none", stroke: RED, "stroke-width": "1.5",
                        });
                    }
                }
            }
            points.replaceChildren();
            hitPoints.replaceChildren();
            const vertices = data.points.map(([, real, imag]) =>
                real === null || imag === null ? [NaN, NaN] : position(real, imag));
            live.setAttribute("d", data.model ? "" : path(vertices));
            for (const [index, [x, y]] of vertices.entries()) {
                if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
                add(points, "circle", {cx: x, cy: y, r: "1.5", fill: "black"});
                if (data.model) add(hitPoints, "circle", {
                    cx: x, cy: y, r: "8", fill: "transparent",
                    "pointer-events": "all", "data-smith-hit": "point", "data-index": index,
                });
            }
            if (!data.model) {
                for (const node of [loadedFill, intrinsicFill, circle, bandwidth, hover]) {
                    node.setAttribute("d", "");
                }
                return;
            }
            const m = data.model;
            const ring = series(0, 2 * Math.PI, 300).map(angle =>
                position(m.center[0] + m.radius * Math.cos(angle),
                    m.center[1] + m.radius * Math.sin(angle)));
            const circlePath = path(ring);
            circle.setAttribute("d", circlePath);
            hover.setAttribute("d", circlePath);
            const angle = 2 * Math.atan(m.bint / m.bloaded);
            function boundary(angles) {
                return angles.map(a => position(
                    m.center[0] + m.radius * Math.cos(m.theta + a),
                    m.center[1] + m.radius * Math.sin(m.theta + a),
                ));
            }
            loadedFill.setAttribute("d", path(boundary([
                ...series(-Math.PI / 2, -angle, 101), ...series(angle, Math.PI / 2, 101),
            ]), true));
            intrinsicFill.setAttribute("d", path(boundary(series(-angle, angle, 151)), true));
            const ends = boundary([-angle, angle]);
            const dx = ends[1][0] - ends[0][0], dy = ends[1][1] - ends[0][1];
            const length = Math.hypot(dx, dy), shrink = length > 2 ? 1 / length : .5;
            bandwidth.setAttribute("d", path([
                [ends[0][0] + dx * shrink, ends[0][1] + dy * shrink],
                [ends[1][0] - dx * shrink, ends[1][1] - dy * shrink],
            ]));
        }

        svg.addEventListener("pointerleave", () => {
            hide();
            svg.dispatchEvent(new CustomEvent("smith-leave"));
        });
        svg.addEventListener("pointermove", event => {
            const hit = event.target.closest("[data-smith-hit]");
            if (!hit || !current || !current.model) {
                hide();
                svg.dispatchEvent(new CustomEvent("smith-leave"));
                return;
            }
            const cursorPoint = svg.createSVGPoint();
            cursorPoint.x = event.clientX;
            cursorPoint.y = event.clientY;
            const cursor = cursorPoint.matrixTransform(svg.getScreenCTM().inverse());
            const m = current.model;
            let frequency, real, imag, measured;
            if (hit.dataset.smithHit === "point") {
                const sample = current.points[Number(hit.dataset.index)];
                [frequency, real, imag] = sample;
                const magnitude = Math.hypot(real, imag);
                measured = magnitude < 1 ? (1 + magnitude) / (1 - magnitude) : Infinity;
            } else {
                const x = (cursor.x - CX) / SCALE, y = (CY - cursor.y) / SCALE;
                const theta = Math.atan2(y - m.center[1], x - m.center[0]);
                const delta = Math.atan2(Math.sin(theta - m.theta), Math.cos(theta - m.theta));
                frequency = m.fres + m.bloaded / 2 * Math.tan(delta / 2);
                real = m.center[0] + m.radius * Math.cos(theta);
                imag = m.center[1] + m.radius * Math.sin(theta);
                measured = null;
            }
            if (!Number.isFinite(frequency) || frequency <= 0) {
                hide();
                svg.dispatchEvent(new CustomEvent("smith-leave"));
                return;
            }
            const [modelReal, modelImag, modelSWR] = modelAt(m, frequency);
            const detail = {frequency, real, imag, modelReal, modelImag, measured, modelSWR};
            show(detail, cursor.x, cursor.y, false);
            svg.dispatchEvent(new CustomEvent("smith-hover", {detail}));
        });
        return {svg, update, hide, showLinked: detail => {
            const [x, y] = position(detail.real, detail.imag);
            show(detail, x, y, true);
        }};
    }

    function createBars(container, main) {
        const svg = add(container, "svg", {viewBox: "16 0 652 95"});
        svg.style.width = "100%";
        svg.style.height = "auto";
        svg.style.marginTop = "-5.1%";
        const groups = [];
        for (const [name, x] of [["coupling", 18], ["tuning", 350]]) {
            const group = add(svg, "g");
            const title = label(group, "", {
                x: x + 158, y: 22, "text-anchor": "middle", "font-size": "18",
                "font-family": "DejaVu Sans, sans-serif",
            });
            add(group, "rect", {
                ...(main ? {id: `resonance-${name}-help-anchor`} : {}),
                x, y: 28, width: 316, height: 30,
                fill: "transparent",
            });
            const fill = add(group, "rect", {x: x + 158, y: 31, width: 0, height: 24,
                fill: name === "coupling" ? "#ff9900" : BLUE});
            add(group, "rect", {x, y: 28, width: 316, height: 30,
                fill: "none", stroke: "black", "stroke-width": ".6"});
            add(group, "path", {d: `M ${x + 158} 28 V 58`, stroke: "black", "stroke-width": "1"});
            const ticks = add(group, "g", {
                "font-family": "DejaVu Sans, sans-serif", "font-size": "18", fill: "black",
            });
            const left = label(ticks, name === "coupling" ? "0" : "", {x, y: 78});
            const middle = label(ticks, name === "coupling" ? "1" : "", {
                x: x + 158, y: 78, "text-anchor": "middle",
            });
            const right = label(ticks, name === "coupling" ? "2" : "", {
                x: x + 316, y: 78, "text-anchor": "end",
            });
            if (name === "tuning") {
                for (const [node, sign] of [[left, "−"], [right, "+"]]) {
                    add(node, "tspan").textContent = sign;
                    add(node, "tspan", {"font-style": "italic"}).textContent = "B";
                    add(node, "tspan", {"baseline-shift": "sub", "font-size": "11"}).textContent = "int";
                }
            }
            groups.push({group, title, fill, left, middle, right, x});
        }
        function update(data) {
            svg.style.display = data.model ? "" : "none";
            if (!data.model) return;
            const m = data.model, coupling = groups[0], tuning = groups[1];
            coupling.title.textContent = `Kc = ${m.coupling.toFixed(2)}`;
            const cx = coupling.x + Math.max(0, Math.min(2, m.coupling)) * 158;
            coupling.fill.setAttribute("x", Math.min(coupling.x + 158, cx));
            coupling.fill.setAttribute("width", Math.abs(cx - coupling.x - 158));
            const difference = (m.fres - data.target) / 1e6;
            tuning.title.textContent = `Δf = ${difference < 0 ? "−" : "+"}${Math.abs(difference).toFixed(6)} MHz`;
            tuning.middle.textContent = (data.target / 1e6).toFixed(6);
            const tx = tuning.x + 158 + Math.max(-1, Math.min(1, (m.fres - data.target) / m.bint)) * 158;
            tuning.fill.setAttribute("x", Math.min(tuning.x + 158, tx));
            tuning.fill.setAttribute("width", Math.abs(tx - tuning.x - 158));
        }
        return {svg, update};
    }

    const charts = new WeakMap();
    window.updateLiveSvgChart = function (container, serialized) {
        const data = JSON.parse(serialized);
        let chart = charts.get(container);
        if (!chart || !container.contains(chart.root)) {
            const root = document.createElement("div");
            const row = document.createElement("div");
            row.style.display = "flex";
            row.style.alignItems = "flex-start";
            root.appendChild(row);
            const main = container.id === "smith_chart_plot";
            const smith = createSmith(row, main);
            const swr = window.createSWRChart(row, {main});
            swr.svg.style.width = "55%";
            swr.svg.style.height = "auto";
            swr.svg.style.marginLeft = "-10.5%";
            swr.svg.style.marginTop = ".22%";
            swr.svg.style.flexShrink = "0";
            swr.svg.style.pointerEvents = "none";
            const bars = createBars(root, main);
            smith.svg.addEventListener("smith-hover", event => swr.showLinked(event.detail));
            smith.svg.addEventListener("smith-leave", () => swr.hide());
            swr.svg.addEventListener("swr-hover", event => smith.showLinked(event.detail));
            swr.svg.addEventListener("swr-leave", () => smith.hide());
            container.replaceChildren(root);
            chart = {root, smith, swr, bars};
            charts.set(container, chart);
        }
        chart.smith.update(data);
        chart.swr.update({
            points: data.points,
            model: data.model,
            frequencyRange: data.frequencyRange,
            calibrations: data.calibrations.map(calibration => ({
                points: calibration.points.map(point => [point[0], point[3]]),
            })),
        });
        chart.bars.update(data);
    };
})();
