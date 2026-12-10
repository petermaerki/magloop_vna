const svg = this;
const hit = event.target.closest("[data-resonance-model]");
if (!hit || !svg.contains(hit)) {
    for (const node of svg.querySelectorAll("[data-model-tooltip], [data-model-marker]")) {
        node.setAttribute("visibility", "hidden");
    }
    return;
}

const model = JSON.parse(hit.dataset.resonanceModel);
const isSmith = model.kind.startsWith("smith");
const isPoint = model.kind.endsWith("-point");
const otherKind = isSmith ? "swr" : "smith";
const other = JSON.parse(svg.querySelector(`#resonance-hover-${otherKind}`).dataset.resonanceModel);
const point = svg.createSVGPoint();
point.x = event.clientX;
point.y = event.clientY;
const cursor = point.matrixTransform(svg.getScreenCTM().inverse());

function dataPosition(chart, x, y) {
    return [
        chart.axes[0] + (x - chart.xlim[0]) / (chart.xlim[1] - chart.xlim[0])
            * (chart.axes[2] - chart.axes[0]),
        chart.axes[1] + (y - chart.ylim[0]) / (chart.ylim[1] - chart.ylim[0])
            * (chart.axes[3] - chart.axes[1]),
    ];
}

function impedance(real, imag) {
    const denominator = (1 - real) ** 2 + imag ** 2;
    if (denominator < 1e-20) return "∞ Ω";
    const resistance = 50 * (1 - real ** 2 - imag ** 2) / denominator;
    const reactance = 100 * imag / denominator;
    return `${resistance.toFixed(1)} ${reactance < 0 ? "−" : "+"} j${Math.abs(reactance).toFixed(1)} Ω`;
}

function originalImpedance(real, imag) {
    const [cosine, sine] = model.rotation;
    return impedance(real * cosine + imag * sine, imag * cosine - real * sine);
}

function swr(real, imag) {
    const magnitude = Math.hypot(real, imag);
    if (magnitude > 1) return "undefined";
    return magnitude < 1 ? ((1 + magnitude) / (1 - magnitude)).toFixed(2) : "∞";
}

function modelGamma(frequency) {
    const theta = model.theta + 2 * Math.atan(2 * (frequency - model.fres) / model.bloaded);
    return [
        model.center[0] + model.radius * Math.cos(theta),
        model.center[1] + model.radius * Math.sin(theta),
    ];
}

function nearestVisibleSWRPoint(path) {
    if (!path.modelSegments) {
        const number = "[-+]?(?:\\d*\\.\\d+|\\d+\\.?)(?:[eE][-+]?\\d+)?";
        const pattern = new RegExp(`([ML])\\s*(${number})[\\s,]+(${number})`, "g");
        const data = path.getAttribute("d");
        const commands = Array.from(data.matchAll(pattern));
        if (data.replace(pattern, "").trim() || commands.length < 2) {
            throw new Error("Unsupported SWR model path");
        }
        path.modelSegments = [];
        let previous = null;
        for (const [, command, x, y] of commands) {
            const current = [Number(x), Number(y)];
            if (command === "L" && previous) path.modelSegments.push([previous, current]);
            previous = current;
        }
    }
    const minX = Math.min(model.axes[0], model.axes[2]);
    const maxX = Math.max(model.axes[0], model.axes[2]);
    const minY = Math.min(model.axes[1], model.axes[3]);
    const maxY = Math.max(model.axes[1], model.axes[3]);
    const matrix = svg.getScreenCTM();
    const screenPosition = (x, y) => [
        matrix.a * x + matrix.c * y + matrix.e,
        matrix.b * x + matrix.d * y + matrix.f,
    ];
    let nearest = null;
    let minimumDistance = Infinity;
    for (const [start, end] of path.modelSegments) {
        const dx = end[0] - start[0];
        const dy = end[1] - start[1];
        let first = 0;
        let last = 1;
        for (const [p, q] of [
            [-dx, start[0] - minX], [dx, maxX - start[0]],
            [-dy, start[1] - minY], [dy, maxY - start[1]],
        ]) {
            if (p === 0) {
                if (q < 0) first = Infinity;
            } else if (p < 0) {
                first = Math.max(first, q / p);
            } else {
                last = Math.min(last, q / p);
            }
        }
        if (first > last) continue;
        const a = [start[0] + first * dx, start[1] + first * dy];
        const b = [start[0] + last * dx, start[1] + last * dy];
        const sa = screenPosition(...a);
        const sb = screenPosition(...b);
        const vx = sb[0] - sa[0];
        const vy = sb[1] - sa[1];
        const lengthSquared = vx * vx + vy * vy;
        const fraction = lengthSquared === 0 ? 0 : Math.max(0, Math.min(1,
            ((event.clientX - sa[0]) * vx + (event.clientY - sa[1]) * vy) / lengthSquared,
        ));
        const distance = Math.hypot(
            event.clientX - sa[0] - fraction * vx,
            event.clientY - sa[1] - fraction * vy,
        );
        if (distance < minimumDistance) {
            minimumDistance = distance;
            nearest = [a[0] + fraction * (b[0] - a[0]), a[1] + fraction * (b[1] - a[1])];
        }
    }
    if (!nearest) throw new Error("Could not locate a visible SWR model point");
    return nearest;
}

let frequency;
let real;
let imag;
let modelReal;
let modelImag;
let measuredSWR;
let nearestSWRPoint = null;
if (isPoint) {
    let nearest = null;
    let minimumDistance = Infinity;
    for (const sample of model.points) {
        const [sx, sy] = dataPosition(
            model, isSmith ? sample[1] : sample[0] / 1e6, isSmith ? sample[2] : sample[3],
        );
        const distance = Math.hypot(cursor.x - sx, cursor.y - sy);
        if (distance < minimumDistance) {
            minimumDistance = distance;
            nearest = sample;
        }
    }
    [frequency, real, imag, measuredSWR] = nearest;
    [modelReal, modelImag] = modelGamma(frequency);
} else if (isSmith) {
    const x = model.xlim[0] + (cursor.x - model.axes[0]) / (model.axes[2] - model.axes[0])
        * (model.xlim[1] - model.xlim[0]);
    const y = model.ylim[0] + (cursor.y - model.axes[1]) / (model.axes[3] - model.axes[1])
        * (model.ylim[1] - model.ylim[0]);
    const theta = Math.atan2(y - model.center[1], x - model.center[0]);
    const delta = Math.atan2(Math.sin(theta - model.theta), Math.cos(theta - model.theta));
    frequency = model.fres + model.bloaded / 2 * Math.tan(delta / 2);
    real = model.center[0] + model.radius * Math.cos(theta);
    imag = model.center[1] + model.radius * Math.sin(theta);
} else {
    nearestSWRPoint = nearestVisibleSWRPoint(hit.querySelector("path"));
    const x = model.xlim[0] + (nearestSWRPoint[0] - model.axes[0])
        / (model.axes[2] - model.axes[0])
        * (model.xlim[1] - model.xlim[0]);
    frequency = Math.max(model.range[0], Math.min(model.range[1], x * 1e6));
    [real, imag] = modelGamma(frequency);
}

const magnitude = Math.hypot(real, imag);
const modelSWR = magnitude < 1 ? (1 + magnitude) / (1 - magnitude) : Infinity;
const plottedSWR = isPoint ? measuredSWR : modelSWR;
const extrapolated = frequency < model.range[0] || frequency > model.range[1];
function linesFor(smith) {
    const quantity = smith ? "Z (unrotated)" : "SWR";
    const format = smith ? originalImpedance : swr;
    if (isPoint) {
        return [
            `f = ${(frequency / 1e6).toFixed(6)} MHz`,
            `Measured ${quantity} = ${format(real, imag)}`,
            `Model ${quantity} = ${format(modelReal, modelImag)}`,
        ];
    }
    const firstLine = Number.isFinite(frequency) && frequency > 0
        ? `Model${extrapolated ? " (extrapolated)" : ""}: ${(frequency / 1e6).toFixed(6)} MHz`
        : "Model: frequency unavailable";
    return [firstLine, `${quantity} = ${format(real, imag)}`];
}

function hide(which) {
    for (const type of ["tooltip", "marker"]) {
        const node = svg.querySelector(`[data-model-${type}="${which}"]`);
        if (node) node.setAttribute("visibility", "hidden");
    }
}

function show(which, chart, x, y, lines, anchor, markerPosition = null) {
    const ns = "http://www.w3.org/2000/svg";
    let marker = svg.querySelector(`[data-model-marker="${which}"]`);
    if (!marker) {
        marker = document.createElementNS(ns, "circle");
        marker.setAttribute("data-model-marker", which);
        marker.setAttribute("pointer-events", "none");
        marker.setAttribute("fill", "none");
        marker.setAttribute("stroke", "black");
        marker.setAttribute("stroke-width", "1.5");
        marker.setAttribute("r", "5");
        svg.appendChild(marker);
    }
    const [cx, cy] = markerPosition || dataPosition(chart, x, y);
    marker.setAttribute("cx", cx);
    marker.setAttribute("cy", cy);
    marker.setAttribute("visibility", "visible");
    let tooltip = svg.querySelector(`[data-model-tooltip="${which}"]`);
    if (!tooltip) {
        tooltip = document.createElementNS(ns, "g");
        tooltip.setAttribute("data-model-tooltip", which);
        tooltip.setAttribute("pointer-events", "none");
        const background = document.createElementNS(ns, "rect");
        background.setAttribute("fill", "white");
        background.setAttribute("stroke", "#555");
        background.setAttribute("rx", "3");
        tooltip.appendChild(background);
        for (let i = 0; i < 3; i++) {
            const text = document.createElementNS(ns, "text");
            text.setAttribute("font-family", "sans-serif");
            text.setAttribute("font-size", "11");
            text.setAttribute("fill", "black");
            tooltip.appendChild(text);
        }
        svg.appendChild(tooltip);
    }
    const [background, ...textElements] = tooltip.children;
    for (let i = 0; i < textElements.length; i++) {
        const text = textElements[i];
        text.textContent = lines[i] || "";
        if (i < lines.length) text.removeAttribute("visibility");
        else text.setAttribute("visibility", "hidden");
        text.setAttribute("x", "5");
        text.setAttribute("y", 14 * (i + 1));
    }
    tooltip.setAttribute("visibility", "visible");
    const width = Math.max(...textElements.slice(0, lines.length).map(text => text.getBBox().width)) + 10;
    const height = 14 * lines.length + 6;
    background.setAttribute("width", width);
    background.setAttribute("height", height);
    const view = svg.viewBox.baseVal;
    const left = Math.max(view.x, Math.min(anchor[0] + 10, view.x + view.width - width));
    const top = Math.max(view.y, Math.min(anchor[1] + 10, view.y + view.height - height));
    tooltip.setAttribute("transform", `translate(${left} ${top})`);
}

const primaryX = isSmith ? real : frequency / 1e6;
const primaryY = isSmith ? imag : Math.max(model.ylim[0], Math.min(model.ylim[1], plottedSWR));
show("primary", model, primaryX, primaryY, linesFor(isSmith), [cursor.x, cursor.y], nearestSWRPoint);
const otherX = isSmith ? frequency / 1e6 : real;
const otherY = isSmith ? plottedSWR : imag;
if (Number.isFinite(frequency) && frequency > 0 && !extrapolated
    && Number.isFinite(otherY)
    && otherX >= other.xlim[0] && otherX <= other.xlim[1]
    && otherY >= other.ylim[0] && otherY <= other.ylim[1]) {
    show("secondary", other, otherX, otherY, linesFor(!isSmith), dataPosition(other, otherX, otherY));
} else {
    hide("secondary");
}
