# Virtual Worker in a Container — Meeting 2 Notes

Source: Meeting 2 transcript, virtual-worker discussion (approximately 09:17–11:28), cross-checked against the project briefing. The transcript is noisy automatic transcription; uncertain details are called out below.

## Priority and ownership

- After wrapping up the current work, the next priority is running the virtual worker inside a container.
- The user will start this work later. The transcript says they would work on it “today,” then has a garbled follow-up; the project briefing clarifies that the user will start it later. This was a priority and ownership discussion, not a report that container work had begun.
- No container technology, image, deployment environment, or implementation design was selected. The transcript only says “some kind of container.”
- The transcript renders an earlier phrase as “virtual worker inside India.” It is unclear whether “inside India” is literal or a transcription error, so it is not treated as a location requirement.

## Latency is not the current priority

- The existing delay was described as roughly **7–8 seconds**. Some reduction may be possible, but the discussion estimated that it would be difficult to get below roughly **4 seconds** with the current setup. This is an estimate, not a measured container result or an agreed target.
- The briefing records latency as **not a priority now**. The discussion instead noted the value of making it clear to people that the worker heard them and has started working, including what it is doing. No particular status-message implementation was decided.

## Live-model cost

- The live/realtime model was described as about **10× more expensive**: approximately **₹2 per request** for the regular setup versus **₹20 per request** for the live model.
- The transcript's wording about what is included in the request (“taking in” and producing an audio/STT/TTS result) is garbled. Treat the figures as a rough meeting comparison; the exact usage boundary and pricing assumptions were not specified.
- The discussion suggests living with the current approach until the live model becomes cheaper. This was not accompanied by a cost remeasurement or a defined switching threshold.

## Related follow-up, not container design

The adjacent model-routing discussion assigned model blocking to the user: block Anthropic models and the OpenAI models intended for use at the model level on OpenRouter to avoid accidental usage. The exact model list and configuration were not recorded here; this is not an agent implementation task.
