// Adapted from the supplied AgentHQ pixel office.
let soundEnabled = false;
// WebAudio 8-Bit Chiptune Synthesizer (jsfxr-inspired, zero external URLs)
let audioCtx = null;
function ensureAudio() {
  if (!audioCtx) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (AC) audioCtx = new AC();
  }
  if (audioCtx && audioCtx.state === 'suspended') audioCtx.resume();
}

function playChiptuneNotes(notes, wave = 'square', vol = 0.05) {
  if (!soundEnabled) return;
  ensureAudio();
  if (!audioCtx) return;
  const now = audioCtx.currentTime;
  let offset = 0;
  for (const [freq, dur] of notes) {
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.type = wave;
    osc.frequency.setValueAtTime(freq, now + offset);
    gain.gain.setValueAtTime(vol, now + offset);
    gain.gain.exponentialRampToValueAtTime(0.0008, now + offset + dur);
    osc.connect(gain);
    gain.connect(audioCtx.destination);
    osc.start(now + offset);
    osc.stop(now + offset + dur + 0.01);
    offset += dur * 0.9;
  }
}

function playSfx(kind) {
  if (!soundEnabled) return;
  const patterns = {
    click:    [[520, 0.04], [780, 0.04]],
    dispatch: [[330, 0.06], [440, 0.06], [660, 0.1]],
    handoff:  [[440, 0.05], [554, 0.05], [659, 0.08]],
    approved: [[523, 0.06], [659, 0.06], [784, 0.07], [1046, 0.12]],
    replan:   [[440, 0.07], [370, 0.07], [311, 0.12]],
    alert:    [[880, 0.07], [660, 0.07], [880, 0.09]],
    quota:    [[300, 0.09], [240, 0.09], [180, 0.15]],
    done:     [[587, 0.06], [740, 0.06], [880, 0.06], [1175, 0.16]],
    meow:     [[680, 0.06], [920, 0.07], [740, 0.09]],
    arcade:   [[988, 0.06], [1319, 0.16]],
  };
  playChiptuneNotes(patterns[kind] || patterns.click, kind === 'quota' ? 'sawtooth' : 'square', 0.045);
}

export function sound(enabled) {
  soundEnabled = enabled;
  if (enabled) playSfx('click');
  else if (audioCtx) {
    audioCtx.close();
    audioCtx = null;
  }
}

export {playSfx};
