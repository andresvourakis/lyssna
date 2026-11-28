"""Meeting notes: record the microphone and the computer's sound, then turn the recording into a
transcript with speaker labels, on this computer.

capture.py writes the two tracks to disk as they arrive, process.py makes the transcript (speech
detection, echo rejection, Parakeet, speaker separation, turns), store.py keeps the meetings,
and session.py ties them together for the app. Nothing here imports Qt or a platform framework:
the microphone and the computer's sound come in through the constructor."""
