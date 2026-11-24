#ifndef COUCHMIX_SHIM_PULSE_H
#define COUCHMIX_SHIM_PULSE_H

/* Disabled by default. Enable during shim initialization, before a game
 * opens audio, only when COUCHMIX_HEARTBEAT_FD is present. */
void cm_pulse_enable(int enabled);

/* Live-stream mode (COUCHMIX_LIVE_STREAM=1): when paused, ramp audio down
 * to silence and continue writing silence without blocking the producer. */
void cm_pulse_set_live_stream(int live);

/* Called outside the shim's state lock. This changes only our state; all
 * PulseAudio calls remain on the game's audio producer thread. */
void cm_pulse_pause(int pause, int quit);

/* A real dlsym result, or its wrapper when this is a supported PulseAudio
 * entry point. RTLD_NEXT lookups made by the shim must bypass this. */
void *cm_pulse_hook(void *resolved, const char *name);

#ifdef COUCHMIX_PULSE_TEST
/* Deterministic allocation failures in this module only. */
void cm_pulse_test_fail_allocations(unsigned count);
#endif

#endif
