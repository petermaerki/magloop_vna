(() => {
    const TONE_BASE_HZ = 1000;
    const TONE_DEVIATION_HZ = 500;
    const TONE_DURATION_S = 0.2;

    let context = null;
    let generation = 0;
    let resumeTimer = null;

    function status(message) {
        document.getElementById("resonance_beep_status").textContent = message;
    }

    function clearResumeTimer() {
        if (resumeTimer !== null) clearTimeout(resumeTimer);
        resumeTimer = null;
    }

    function fail(error) {
        document.getElementById("resonance_beep").checked = false;
        generation++;
        clearResumeTimer();
        status(`Beep unavailable: ${error.message || error}`);
    }

    document.addEventListener("change", event => {
        if (event.target.id !== "resonance_beep") return;
        const current = ++generation;
        clearResumeTimer();
        if (!event.target.checked) {
            status("");
            return;
        }
        try {
            const AudioContext = window.AudioContext || window.webkitAudioContext;
            if (!AudioContext) throw new Error("Web Audio is not supported");
            if (!context || context.state === "closed") context = new AudioContext();
            status("");
            if (context.state !== "running") {
                status("Starting audio...");
                resumeTimer = setTimeout(() => {
                    if (generation === current) {
                        fail(new Error("Audio did not start. Enable beep to try again."));
                    }
                }, 5000);
                context.resume().then(() => {
                    if (generation !== current) return;
                    clearResumeTimer();
                    if (context.state !== "running") {
                        fail(new Error("Audio could not be started. Enable beep to try again."));
                    } else {
                        status("");
                    }
                }, error => {
                    if (generation === current) fail(error);
                });
            }
        } catch (error) {
            fail(error);
        }
    });

    function tone(frequency, start) {
        const oscillator = context.createOscillator();
        const gain = context.createGain();
        oscillator.type = "sine";
        oscillator.frequency.setValueAtTime(TONE_BASE_HZ, start);
        oscillator.frequency.linearRampToValueAtTime(frequency, start + TONE_DURATION_S);
        gain.gain.setValueAtTime(0, start);
        gain.gain.linearRampToValueAtTime(0.12, start + TONE_DURATION_S * 0.15);
        gain.gain.setValueAtTime(0.12, start + TONE_DURATION_S * 0.85);
        gain.gain.linearRampToValueAtTime(0, start + TONE_DURATION_S);
        oscillator.connect(gain);
        gain.connect(context.destination);
        oscillator.onended = () => {
            oscillator.disconnect();
            gain.disconnect();
        };
        oscillator.start(start);
        oscillator.stop(start + TONE_DURATION_S);
    }

    window.resonanceBeep = {
        play(delta) {
            if (!context || context.state !== "running") {
                if (resumeTimer !== null) {
                    status("Starting audio...");
                } else {
                    fail(new Error("Audio interrupted. Enable beep to try again."));
                }
                return;
            }
            try {
                tone(TONE_BASE_HZ + TONE_DEVIATION_HZ * delta, context.currentTime);
            } catch (error) {
                fail(error);
            }
        },
    };
})();
