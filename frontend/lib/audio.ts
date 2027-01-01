/** Rejects with the browser's error if the microphone cannot be used. */
export async function checkMicrophone(): Promise<void> {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new DOMException("No microphone access in this browser.", "NotFoundError");
  }
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  stream.getTracks().forEach((track) => track.stop());
}

/** Two short rings between hanging up one clinic and reaching the next. */
export async function ringTone(): Promise<void> {
  const context = new AudioContext();
  const gain = context.createGain();
  gain.gain.value = 0;
  gain.connect(context.destination);
  for (const frequency of [440, 480]) {
    const oscillator = context.createOscillator();
    oscillator.frequency.value = frequency;
    oscillator.connect(gain);
    oscillator.start();
    oscillator.stop(context.currentTime + 1.4);
  }
  for (const start of [0, 0.8]) {
    gain.gain.setValueAtTime(0.06, context.currentTime + start);
    gain.gain.setValueAtTime(0, context.currentTime + start + 0.5);
  }
  await new Promise((resolve) => setTimeout(resolve, 1400));
  await context.close();
}
