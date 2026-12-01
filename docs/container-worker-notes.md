# Virtual Worker — Next Plan and Latency

Source: meeting 2 transcript (virtual-worker discussion).

## Next plan

Make the virtual worker run inside a virtual machine or container. No technology or design has been chosen yet.

## Latency

- Current latency is about 7–8 seconds.
- It is unlikely to go below about 4 seconds, so latency cannot be reduced much further.
- The focus therefore moves to the conversation layer, to reduce perceived latency.

## Conversation layer

- As soon as the user stops talking, Friday acknowledges the request with a fixed response and starts working on it immediately, instead of waiting for the request to finish.
- Use a fixed response for every step, so the user always knows what Friday is doing.
