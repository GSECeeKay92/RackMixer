#define _POSIX_C_SOURCE 200809L
#include <jack/jack.h>
#include <inttypes.h>
#include <math.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include "equalizer.h"
#include "fx_shared.h"

#define INITIAL_CHANNELS 6
#define MAX_CHANNELS 24
#define MAX_OUTPUTS 8
#define SIDE_COUNT 2
#define AUX_COUNT 3
#define AUX_PORTS (AUX_COUNT * SIDE_COUNT)
#define AUX_ROUTE_BITS (AUX_PORTS * AUX_PORTS)
#define FLAG_BIT UINT32_C(0x80000000)
#define SLOT_ACTIVE 1u
#define SLOT_BUSY 2u
#define SLOT_RETIRING 4u

_Static_assert(sizeof(float) == sizeof(uint32_t), "32-bit PCM floats required");
_Static_assert(ATOMIC_INT_LOCK_FREE == 2 && ATOMIC_LLONG_LOCK_FREE == 2,
               "Mixing requires lock-free 32-bit and 64-bit atomics");
_Static_assert(MAX_CHANNELS <= 32, "The output input mask must fit in 32 bits");

typedef struct {
    jack_port_t *ports[SIDE_COUNT];
    uint32_t number;
    bool mono;
    atomic_uint state;
    atomic_ullong control;
    atomic_uint peaks[SIDE_COUNT];
    atomic_uint pre_fader_peaks[SIDE_COUNT];
    float smoothed_gain[SIDE_COUNT];
    _Atomic(FxShared *) fx;
    atomic_uint fx_readers;
} Strip;

typedef struct {
    atomic_uint targets[AUX_COUNT];
    float gains[SIDE_COUNT][AUX_COUNT];
} AuxSends;

typedef struct {
    jack_client_t *client;
    atomic_uint alive;
    atomic_uint sample_rate;
    atomic_uint buffer_size;
    atomic_ullong xruns;
    Strip channels[MAX_CHANNELS];
    InputEq input_eq[MAX_CHANNELS];
    Strip master;
    Strip outputs[MAX_OUTPUTS];
    /* Each bus snapshots its assigned inputs and their PRE flags together. */
    atomic_ullong output_routes[MAX_OUTPUTS];
    Strip aux[AUX_COUNT];
    jack_port_t *aux_returns[AUX_COUNT][SIDE_COUNT];
    AuxSends aux_sends[MAX_CHANNELS];
    AuxSends master_sends;
    AuxSends output_sends[MAX_OUTPUTS];
    atomic_ullong aux_plan;
} Mixer;

typedef struct {
    float *buffers[SIDE_COUNT];
    float gain;
    float fold;
    uint32_t inputs;
    uint32_t pre_inputs;
} OutputCycle;

typedef struct {
    float *buffer;
    float scale;
    bool pre_fader;
} SendTarget;

typedef struct {
    float *buffer;
    float *gain;
    float target;
} AuxTarget;

static uint32_t float_bits(float value)
{
    uint32_t bits;
    memcpy(&bits, &value, sizeof(bits));
    return bits;
}

static float bits_float(uint32_t bits)
{
    float value;
    memcpy(&value, &bits, sizeof(value));
    return value;
}

/* Gains are positive, so bit 31 of each float can carry a switch state. */
static uint64_t pack_channel(float left, float right, bool muted, bool solo)
{
    uint32_t left_bits = float_bits(left) | (muted ? FLAG_BIT : 0);
    uint32_t right_bits = float_bits(right) | (solo ? FLAG_BIT : 0);
    return ((uint64_t)right_bits << 32) | left_bits;
}

static uint32_t pack_output(float gain, bool muted)
{
    return float_bits(gain) | (muted ? FLAG_BIT : 0);
}

static float active_gain(uint32_t gain_bits)
{
    return (gain_bits & FLAG_BIT) ? 0.0f : bits_float(gain_bits);
}

static void init_strip(Strip *strip, uint64_t control)
{
    atomic_init(&strip->state, 0);
    atomic_init(&strip->control, control);
    atomic_init(&strip->fx, NULL);
    atomic_init(&strip->fx_readers, 0);
    for (unsigned side = 0; side < SIDE_COUNT; ++side) {
        atomic_init(&strip->peaks[side], float_bits(0.0f));
        atomic_init(&strip->pre_fader_peaks[side], float_bits(0.0f));
        strip->smoothed_gain[side] = 1.0f;
    }
}

static void init_aux_sends(AuxSends *sends)
{
    for (unsigned bus = 0; bus < AUX_COUNT; ++bus)
        atomic_init(&sends->targets[bus], 0);
}

static void reset_strip(Strip *strip, uint64_t control)
{
    atomic_store_explicit(&strip->control, control, memory_order_relaxed);
    for (unsigned side = 0; side < SIDE_COUNT; ++side) {
        atomic_store_explicit(&strip->peaks[side], float_bits(0.0f), memory_order_relaxed);
        atomic_store_explicit(&strip->pre_fader_peaks[side], float_bits(0.0f), memory_order_relaxed);
        strip->smoothed_gain[side] = 1.0f;
    }
}

static void reset_aux_sends(AuxSends *sends)
{
    memset(sends->gains, 0, sizeof(sends->gains));
    for (unsigned i = 0; i < AUX_COUNT; ++i)
        atomic_store_explicit(&sends->targets[i], 0, memory_order_relaxed);
}

static bool claim_strip(Strip *strip)
{
    unsigned active = SLOT_ACTIVE;
    return atomic_compare_exchange_strong_explicit(&strip->state, &active,
                                                   SLOT_ACTIVE | SLOT_BUSY, memory_order_acquire,
                                                   memory_order_relaxed);
}

static void release_strip(Strip *strip)
{
    atomic_fetch_and_explicit(&strip->state, ~SLOT_BUSY, memory_order_release);
}

static bool strip_active(const Strip *strip)
{
    unsigned state = atomic_load_explicit(&strip->state, memory_order_relaxed);
    return (state & SLOT_ACTIVE) && !(state & SLOT_RETIRING);
}

static void replace_fx(Strip *strip, FxShared *replacement)
{
    FxShared *old = atomic_exchange(&strip->fx, replacement);
    if (!old)
        return;
    const struct timespec delay = {.tv_nsec = 500000};
    while (atomic_load(&strip->fx_readers))
        nanosleep(&delay, NULL);
    munmap(old, sizeof(*old));
}

static void read_fx(Strip *strip, const float *input[SIDE_COUNT], jack_nframes_t frames, unsigned rate)
{
    atomic_fetch_add(&strip->fx_readers, 1);
    FxShared *rack = atomic_load(&strip->fx);
    if (!rack || frames > FX_FRAMES || atomic_load_explicit(&rack->status, memory_order_acquire) != FX_RUNNING)
        return;
    uint32_t sequence = rack->next_sequence++;
    FxBlock *previous = NULL;
    FxBlock *free_block = NULL;
    bool ready = false;
    for (unsigned index = 0; index < FX_BLOCKS; ++index) {
        FxBlock *block = &rack->blocks[index];
        unsigned state = atomic_load_explicit(&block->state, memory_order_acquire);
        if (state != FX_EMPTY && block->sequence == sequence - 1) {
            if (block->frames == frames && block->rate == rate) {
                previous = block;
                ready = state == FX_DONE;
            }
        } else if (state == FX_EMPTY || state == FX_DONE) {
            free_block = block;
        }
    }
    if (free_block) {
        free_block->sequence = sequence;
        free_block->rate = rate;
        free_block->frames = frames;
        for (unsigned side = 0; side < SIDE_COUNT; ++side)
            memcpy(free_block->input[side], input[side], frames * sizeof(float));
        atomic_store_explicit(&free_block->state, FX_READY, memory_order_release);
    }
    if (previous) {
        for (unsigned side = 0; side < SIDE_COUNT; ++side)
            input[side] = ready ? previous->output[side] : previous->input[side];
    }
}

static unsigned prepare_sends(AuxSends *state, const OutputCycle *aux, unsigned side, AuxTarget targets[AUX_COUNT])
{
    unsigned count = 0;
    if (!aux)
        return count;
    for (unsigned bus = 0; bus < AUX_COUNT; ++bus) {
        float target = bits_float(atomic_load_explicit(&state->targets[bus], memory_order_relaxed));
        float *gain = &state->gains[side][bus];
        if (fabsf(*gain - target) < 1e-6f)
            *gain = target;
        if (*gain || target)
            targets[count++] = (AuxTarget){aux[bus].buffers[side], gain, target};
    }
    return count;
}

static void update_peak(atomic_uint *peak, float instant, float decay)
{
    float previous = bits_float(atomic_load_explicit(peak, memory_order_relaxed));
    float display = fmaxf(instant, previous * decay);
    atomic_store_explicit(peak, float_bits(display < 1e-8f ? 0.0f : display),
                          memory_order_relaxed);
}

static float start_gain(const Strip *strip, unsigned side, float target)
{
    float gain = strip->smoothed_gain[side];
    return fabsf(gain - target) < 1e-6f ? target : gain;
}

static void mix_input_side(Strip *strip, unsigned side, const float *input, float *master,
                           const SendTarget *sends, unsigned send_count, const AuxTarget *aux_sends,
                           unsigned aux_count, jack_nframes_t frames,
                           float target, float smoothing, float decay, EqFilter *filters)
{
    float gain = start_gain(strip, side, target);
    float aux_gain[AUX_COUNT];
    for (unsigned aux = 0; aux < aux_count; ++aux)
        aux_gain[aux] = *aux_sends[aux].gain;
    float peak = 0.0f;
    float pre_fader_peak = 0.0f;
    for (jack_nframes_t i = 0; i < frames; ++i) {
        gain += (target - gain) * smoothing;
        float pre_fader = filters ? eq_sample(filters, input[i]) : input[i];
        float magnitude = fabsf(pre_fader);
        if (magnitude > pre_fader_peak)
            pre_fader_peak = magnitude;
        float sample = pre_fader * gain;
        master[i] += sample;
        for (unsigned send = 0; send < send_count; ++send) {
            float routed = sends[send].pre_fader ? pre_fader : sample;
            sends[send].buffer[i] += routed * sends[send].scale;
        }
        for (unsigned aux = 0; aux < aux_count; ++aux) {
            aux_gain[aux] += (aux_sends[aux].target - aux_gain[aux]) * smoothing;
            aux_sends[aux].buffer[i] += sample * aux_gain[aux];
        }
        peak = fmaxf(peak, fabsf(sample));
    }
    strip->smoothed_gain[side] = gain;
    for (unsigned aux = 0; aux < aux_count; ++aux)
        *aux_sends[aux].gain = aux_gain[aux];
    if (filters) {
        for (unsigned band = 0; band < EQ_FILTER_COUNT; ++band) {
            if (fabs(filters[band].z1) < 1e-25)
                filters[band].z1 = 0;
            if (fabs(filters[band].z2) < 1e-25)
                filters[band].z2 = 0;
        }
    }
    update_peak(&strip->peaks[side], peak, decay);
    update_peak(&strip->pre_fader_peaks[side], pre_fader_peak, decay);
}

static void mix_input(Strip *strip, InputEq *eq, unsigned index, uint64_t control, bool silence,
                      float *master[SIDE_COUNT], const OutputCycle *outputs, uint32_t output_mask,
                      const OutputCycle *aux, AuxSends *sends_state, jack_nframes_t frames, unsigned rate,
                      float smoothing, float decay)
{
    uint32_t left = (uint32_t)control;
    uint32_t right = (uint32_t)(control >> 32);
    bool muted = silence || (left & FLAG_BIT);
    float gains[SIDE_COUNT] = {muted ? 0.0f : bits_float(left),
                               muted ? 0.0f : bits_float(right & ~FLAG_BIT)};
    const float *inputs[SIDE_COUNT];
    inputs[0] = jack_port_get_buffer(strip->ports[0], frames);
    inputs[1] = strip->mono ? inputs[0] : jack_port_get_buffer(strip->ports[1], frames);
    read_fx(strip, inputs, frames, rate);
    eq_prepare(eq, rate);
    bool equalize = false;
    for (unsigned band = 0; band < EQ_FILTER_COUNT; ++band)
        equalize |= eq->side[0][band].active;

    uint32_t source_mask = UINT32_C(1) << index;
    for (unsigned side = 0; side < SIDE_COUNT; ++side) {
        SendTarget sends[MAX_OUTPUTS];
        unsigned send_count = 0;
        for (unsigned bus = 0; bus < MAX_OUTPUTS; ++bus) {
            if (!(output_mask & (UINT32_C(1) << bus)) ||
                !(outputs[bus].inputs & source_mask))
                continue;
            sends[send_count++] = (SendTarget){outputs[bus].buffers[side], outputs[bus].fold,
                                               (outputs[bus].pre_inputs & source_mask) != 0};
        }
        AuxTarget aux_sends[AUX_COUNT];
        unsigned aux_count = prepare_sends(sends_state, aux, side, aux_sends);
        mix_input_side(strip, side, inputs[side], master[side], sends, send_count,
                       aux_sends, aux_count, frames, gains[side], smoothing, decay,
                       equalize ? eq->side[side] : NULL);
    }
    atomic_fetch_sub(&strip->fx_readers, 1);
}

static OutputCycle prepare_output(Strip *strip, jack_port_t *returns[SIDE_COUNT], jack_nframes_t frames)
{
    uint64_t control = atomic_load_explicit(&strip->control, memory_order_relaxed);
    OutputCycle output = {
        .gain = active_gain((uint32_t)control),
        .fold = strip->mono ? 0.5f : 1.0f,
    };
    unsigned port_count = strip->mono ? 1 : SIDE_COUNT;
    for (unsigned side = 0; side < port_count; ++side) {
        output.buffers[side] = jack_port_get_buffer(strip->ports[side], frames);
        if (returns) {
            const float *input = jack_port_get_buffer(returns[side], frames);
            memmove(output.buffers[side], input, frames * sizeof(float));
        } else {
            memset(output.buffers[side], 0, frames * sizeof(float));
        }
    }
    if (strip->mono)
        output.buffers[1] = output.buffers[0];
    return output;
}

static void finish_output(Strip *strip, const OutputCycle *output, const OutputCycle *aux,
                          AuxSends *sends_state, jack_nframes_t frames, unsigned rate, float smoothing, float decay)
{
    unsigned port_count = strip->mono ? 1 : SIDE_COUNT;
    const float *inputs[SIDE_COUNT] = {output->buffers[0], output->buffers[1]};
    read_fx(strip, inputs, frames, rate);
    for (unsigned side = 0; side < port_count; ++side) {
        float *buffer = output->buffers[side];
        float target = output->gain;
        float gain = start_gain(strip, side, target);
        AuxTarget sends[AUX_COUNT];
        unsigned count = prepare_sends(sends_state, aux, side, sends);
        float send_gain[AUX_COUNT];
        for (unsigned bus = 0; bus < count; ++bus)
            send_gain[bus] = *sends[bus].gain;
        float peak = 0.0f;
        for (jack_nframes_t i = 0; i < frames; ++i) {
            gain += (target - gain) * smoothing;
            float sample = strip->mono ? 0.5f * (inputs[0][i] + inputs[1][i]) : inputs[side][i];
            buffer[i] = sample * gain;
            for (unsigned bus = 0; bus < count; ++bus) {
                send_gain[bus] += (sends[bus].target - send_gain[bus]) * smoothing;
                sends[bus].buffer[i] += buffer[i] * send_gain[bus];
            }
            peak = fmaxf(peak, fabsf(buffer[i]));
        }
        strip->smoothed_gain[side] = gain;
        for (unsigned bus = 0; bus < count; ++bus)
            *sends[bus].gain = send_gain[bus];
        update_peak(&strip->peaks[side], peak, decay);
    }
    if (strip->mono && aux) {
        AuxTarget sends[AUX_COUNT];
        unsigned count = prepare_sends(sends_state, aux, 1, sends);
        for (unsigned bus = 0; bus < count; ++bus) {
            float gain = *sends[bus].gain;
            for (jack_nframes_t i = 0; i < frames; ++i) {
                gain += (sends[bus].target - gain) * smoothing;
                sends[bus].buffer[i] += output->buffers[0][i] * gain;
            }
            *sends[bus].gain = gain;
        }
    }
    atomic_fetch_sub(&strip->fx_readers, 1);
}

static void finish_aux(Mixer *mixer, OutputCycle aux[AUX_COUNT], jack_nframes_t frames, unsigned rate,
                       float smoothing, float decay)
{
    /* Each output side holds a return-port mask. The high bits hold the bus order. */
    uint64_t plan = atomic_load_explicit(&mixer->aux_plan, memory_order_relaxed);
    for (unsigned step = 0; step < AUX_COUNT; ++step) {
        unsigned bus = (plan >> (AUX_ROUTE_BITS + 2 * step)) & 3u;
        finish_output(&mixer->aux[bus], &aux[bus], NULL, NULL, frames, rate, smoothing, decay);
        for (unsigned side = 0; side < SIDE_COUNT; ++side) {
            unsigned source = bus * SIDE_COUNT + side;
            uint64_t targets = plan >> (source * AUX_PORTS);
            for (unsigned target = 0; target < AUX_PORTS; ++target) {
                if (!(targets & (UINT64_C(1) << target)))
                    continue;
                const float *input = aux[bus].buffers[side];
                float *output = aux[target / SIDE_COUNT].buffers[target % SIDE_COUNT];
                for (jack_nframes_t i = 0; i < frames; ++i)
                    output[i] += input[i];
            }
        }
    }
}

static int process(jack_nframes_t frames, void *data)
{
    Mixer *mixer = data;
    unsigned rate = atomic_load_explicit(&mixer->sample_rate, memory_order_relaxed);
    float smoothing = -expm1f(-1.0f / (0.004f * rate));
    float decay = exp2f(-(float)frames / (0.25f * rate));

    /* Claim inputs before snapshotting sends so a reused slot cannot inherit an old send. */
    uint32_t channel_mask = 0;
    uint64_t channel_controls[MAX_CHANNELS];
    bool has_solo = false;
    for (unsigned i = 0; i < MAX_CHANNELS; ++i) {
        if (!claim_strip(&mixer->channels[i]))
            continue;
        channel_mask |= UINT32_C(1) << i;
        channel_controls[i] = atomic_load_explicit(&mixer->channels[i].control, memory_order_relaxed);
        has_solo |= (channel_controls[i] >> 63) != 0;
    }

    OutputCycle master = prepare_output(&mixer->master, NULL, frames);
    OutputCycle aux[AUX_COUNT];
    for (unsigned bus = 0; bus < AUX_COUNT; ++bus)
        aux[bus] = prepare_output(&mixer->aux[bus], mixer->aux_returns[bus], frames);
    OutputCycle outputs[MAX_OUTPUTS];
    uint32_t output_mask = 0;
    for (unsigned i = 0; i < MAX_OUTPUTS; ++i) {
        if (!claim_strip(&mixer->outputs[i]))
            continue;
        output_mask |= UINT32_C(1) << i;
        outputs[i] = prepare_output(&mixer->outputs[i], NULL, frames);
        uint64_t routes = atomic_load_explicit(&mixer->output_routes[i], memory_order_relaxed);
        outputs[i].inputs = (uint32_t)routes;
        outputs[i].pre_inputs = (uint32_t)(routes >> 32);
    }

    for (unsigned i = 0; i < MAX_CHANNELS; ++i) {
        if (!(channel_mask & (UINT32_C(1) << i)))
            continue;
        bool silence = has_solo && !(channel_controls[i] >> 63);
        mix_input(&mixer->channels[i], &mixer->input_eq[i], i, channel_controls[i], silence, master.buffers,
                  outputs, output_mask, aux, &mixer->aux_sends[i], frames, rate, smoothing, decay);
        release_strip(&mixer->channels[i]);
    }

    finish_output(&mixer->master, &master, aux, &mixer->master_sends, frames, rate, smoothing, decay);
    for (unsigned i = 0; i < MAX_OUTPUTS; ++i) {
        if (!(output_mask & (UINT32_C(1) << i)))
            continue;
        finish_output(&mixer->outputs[i], &outputs[i], aux, &mixer->output_sends[i], frames, rate, smoothing, decay);
        release_strip(&mixer->outputs[i]);
    }
    finish_aux(mixer, aux, frames, rate, smoothing, decay);
    return 0;
}

static int sample_rate_changed(jack_nframes_t rate, void *data)
{
    Mixer *mixer = data;
    atomic_store_explicit(&mixer->sample_rate, rate, memory_order_relaxed);
    return 0;
}

static int buffer_size_changed(jack_nframes_t frames, void *data)
{
    Mixer *mixer = data;
    atomic_store_explicit(&mixer->buffer_size, frames, memory_order_relaxed);
    return 0;
}

static int xrun(void *data)
{
    Mixer *mixer = data;
    atomic_fetch_add_explicit(&mixer->xruns, 1, memory_order_relaxed);
    return 0;
}

static void server_shutdown(void *data)
{
    Mixer *mixer = data;
    atomic_store_explicit(&mixer->alive, 0, memory_order_relaxed);
}

static bool register_ports(Mixer *mixer, jack_port_t *ports[SIDE_COUNT], bool mono,
                           const char *name, unsigned long direction)
{
    const char sides[SIDE_COUNT] = {'L', 'R'};
    char port_name[32];
    unsigned port_count = mono ? 1 : SIDE_COUNT;
    for (unsigned side = 0; side < port_count; ++side) {
        if (ports[side])
            continue;
        if (mono)
            snprintf(port_name, sizeof(port_name), "%s", name);
        else
            snprintf(port_name, sizeof(port_name), "%s %c", name, sides[side]);
        ports[side] = jack_port_register(mixer->client, port_name, JACK_DEFAULT_AUDIO_TYPE, direction, 0);
        if (!ports[side])
            return false;
    }
    return true;
}

static bool register_aux_ports(Mixer *mixer)
{
    for (unsigned bus = 0; bus < AUX_COUNT; ++bus) {
        char output[24], input[24];
        snprintf(output, sizeof(output), "Aux %u", bus + 1);
        snprintf(input, sizeof(input), "Aux %u Return", bus + 1);
        if (!register_ports(mixer, mixer->aux[bus].ports, false, output, JackPortIsOutput) ||
            !register_ports(mixer, mixer->aux_returns[bus], false, input, JackPortIsInput))
            return false;
    }
    return true;
}

static bool unregister_ports(Mixer *mixer, Strip *strip)
{
    for (unsigned side = 0; side < SIDE_COUNT; ++side) {
        if (!strip->ports[side])
            continue;
        if (jack_port_unregister(mixer->client, strip->ports[side]))
            return false;
        strip->ports[side] = NULL;
    }
    return true;
}

/* Port registration and removal are serialized by the control thread. */
static int add_strip(Mixer *mixer, Strip *strips, unsigned capacity, const char *prefix,
                     bool mono, uint32_t number, unsigned long direction, char *error,
                     size_t error_size)
{
    if (!number) {
        snprintf(error, error_size, "Ungültige Kanalnummer.");
        return -1;
    }
    char name[24];
    snprintf(name, sizeof(name), "%s %" PRIu32, prefix, number);
    unsigned slot = capacity;
    for (unsigned i = 0; i < capacity; ++i) {
        unsigned state = atomic_load_explicit(&strips[i].state, memory_order_relaxed);
        if (!state && slot == capacity)
            slot = i;
        if (state && strips[i].number == number) {
            snprintf(error, error_size, "%s ist bereits vorhanden.", name);
            return -1;
        }
    }
    if (slot == capacity) {
        snprintf(error, error_size, "Das Limit von %u Kanälen ist erreicht.", capacity);
        return -1;
    }

    Strip *strip = &strips[slot];
    strip->mono = mono;
    strip->number = number;
    reset_strip(strip, direction == JackPortIsInput ? pack_channel(1.0f, 1.0f, false, false) :
                                                    pack_output(1.0f, false));
    if (direction == JackPortIsInput) {
        reset_aux_sends(&mixer->aux_sends[slot]);
        eq_reset(&mixer->input_eq[slot]);
    } else {
        atomic_store_explicit(&mixer->output_routes[slot], 0, memory_order_relaxed);
        reset_aux_sends(&mixer->output_sends[slot]);
    }
    if (!register_ports(mixer, strip->ports, mono, name, direction)) {
        if (atomic_load_explicit(&mixer->alive, memory_order_relaxed) &&
            !unregister_ports(mixer, strip))
            atomic_store_explicit(&mixer->alive, 0, memory_order_relaxed);
        snprintf(error, error_size, "Die JACK-Ports für %s konnten nicht registriert werden.", name);
        return -1;
    }
    /* The audio callback may use the strip only after all of its ports are registered. */
    atomic_store_explicit(&strip->state, SLOT_ACTIVE, memory_order_release);
    return (int)slot;
}

int klangpult_add_channel(Mixer *mixer, unsigned mono, uint32_t number, char *error, size_t error_size)
{
    return add_strip(mixer, mixer->channels, MAX_CHANNELS, "Channel", mono, number,
                     JackPortIsInput, error, error_size);
}

int klangpult_add_output(Mixer *mixer, unsigned mono, uint32_t number, char *error, size_t error_size)
{
    return add_strip(mixer, mixer->outputs, MAX_OUTPUTS, "Output", mono, number,
                     JackPortIsOutput, error, error_size);
}

static int remove_strip(Mixer *mixer, unsigned slot, bool input, char *error, size_t error_size)
{
    Strip *strips = input ? mixer->channels : mixer->outputs;
    unsigned capacity = input ? MAX_CHANNELS : MAX_OUTPUTS;
    if (slot >= capacity || !strip_active(&strips[slot])) {
        snprintf(error, error_size, "Unbekannter JACK-Kanal.");
        return -1;
    }

    Strip *strip = &strips[slot];
    char name[24];
    snprintf(name, sizeof(name), "%s %" PRIu32, input ? "Channel" : "Output", strip->number);
    /* A retiring strip cannot be claimed by the callback again. */
    atomic_fetch_or_explicit(&strip->state, SLOT_RETIRING, memory_order_acq_rel);
    const struct timespec delay = {.tv_nsec = 1000000};
    while ((atomic_load_explicit(&strip->state, memory_order_acquire) & SLOT_BUSY) &&
           atomic_load_explicit(&mixer->alive, memory_order_relaxed))
        nanosleep(&delay, NULL);

    if (!atomic_load_explicit(&mixer->alive, memory_order_relaxed)) {
        snprintf(error, error_size, "Die JACK-Verbindung wurde getrennt.");
        return -1;
    }
    if (!unregister_ports(mixer, strip)) {
        if (atomic_load_explicit(&mixer->alive, memory_order_relaxed) &&
            register_ports(mixer, strip->ports, strip->mono, name, input ? JackPortIsInput : JackPortIsOutput)) {
            atomic_store_explicit(&strip->state, SLOT_ACTIVE, memory_order_release);
        } else {
            atomic_store_explicit(&mixer->alive, 0, memory_order_relaxed);
        }
        snprintf(error, error_size, "Die JACK-Ports für %s konnten nicht entfernt werden.", name);
        return -1;
    }

    if (input) {
        uint64_t bit = UINT64_C(1) << slot;
        for (unsigned i = 0; i < MAX_OUTPUTS; ++i)
            atomic_fetch_and_explicit(&mixer->output_routes[i], ~(bit | (bit << 32)), memory_order_relaxed);
    }
    replace_fx(strip, NULL);
    atomic_store_explicit(&strip->state, 0, memory_order_release);
    return 0;
}

int klangpult_remove_channel(Mixer *mixer, unsigned slot, char *error, size_t error_size)
{
    return remove_strip(mixer, slot, true, error, error_size);
}

int klangpult_remove_output(Mixer *mixer, unsigned slot, char *error, size_t error_size)
{
    return remove_strip(mixer, slot, false, error, error_size);
}

Mixer *klangpult_open(const char *client_name, unsigned initial_channels, char *error,
                      size_t error_size)
{
    Mixer *mixer = calloc(1, sizeof(*mixer));
    if (!mixer) {
        snprintf(error, error_size, "Cannot allocate mixer");
        return NULL;
    }
    atomic_init(&mixer->alive, 1);
    for (unsigned i = 0; i < MAX_CHANNELS; ++i) {
        init_strip(&mixer->channels[i], pack_channel(1.0f, 1.0f, false, false));
        init_aux_sends(&mixer->aux_sends[i]);
        eq_init(&mixer->input_eq[i]);
    }
    init_strip(&mixer->master, pack_output(1.0f, false));
    init_aux_sends(&mixer->master_sends);
    for (unsigned i = 0; i < MAX_OUTPUTS; ++i) {
        init_strip(&mixer->outputs[i], pack_output(1.0f, false));
        atomic_init(&mixer->output_routes[i], 0);
        init_aux_sends(&mixer->output_sends[i]);
    }
    uint64_t default_plan = 0;
    for (unsigned bus = 0; bus < AUX_COUNT; ++bus) {
        init_strip(&mixer->aux[bus], pack_output(1.0f, false));
        default_plan |= (uint64_t)bus << (AUX_ROUTE_BITS + 2 * bus);
    }
    atomic_init(&mixer->aux_plan, default_plan);

    jack_status_t status = 0;
    mixer->client = jack_client_open(client_name, JackNoStartServer, &status);
    if (!mixer->client) {
        snprintf(error, error_size, "Cannot connect to JACK (status 0x%x)", (unsigned)status);
        free(mixer);
        return NULL;
    }

    atomic_init(&mixer->sample_rate, jack_get_sample_rate(mixer->client));
    atomic_init(&mixer->buffer_size, jack_get_buffer_size(mixer->client));
    atomic_init(&mixer->xruns, 0);
    jack_on_shutdown(mixer->client, server_shutdown, mixer);
    for (unsigned i = 0; initial_channels && i < INITIAL_CHANNELS; ++i) {
        if (klangpult_add_channel(mixer, false, i + 1, error, error_size) < 0)
            goto close_client;
    }
    if (!register_ports(mixer, mixer->master.ports, false, "Master", JackPortIsOutput) ||
        !register_aux_ports(mixer) ||
        jack_set_sample_rate_callback(mixer->client, sample_rate_changed, mixer) ||
        jack_set_buffer_size_callback(mixer->client, buffer_size_changed, mixer) ||
        jack_set_xrun_callback(mixer->client, xrun, mixer) ||
        jack_set_process_callback(mixer->client, process, mixer) ||
        jack_activate(mixer->client)) {
        snprintf(error, error_size, "Cannot register or activate the JACK mixer");
        goto close_client;
    }
    return mixer;

close_client:
    jack_client_close(mixer->client);
    free(mixer);
    return NULL;
}

void klangpult_close(Mixer *mixer)
{
    jack_client_close(mixer->client);
    replace_fx(&mixer->master, NULL);
    for (unsigned i = 0; i < MAX_CHANNELS; ++i)
        replace_fx(&mixer->channels[i], NULL);
    for (unsigned i = 0; i < MAX_OUTPUTS; ++i)
        replace_fx(&mixer->outputs[i], NULL);
    for (unsigned i = 0; i < AUX_COUNT; ++i)
        replace_fx(&mixer->aux[i], NULL);
    free(mixer);
}

jack_client_t *klangpult_client(Mixer *mixer)
{
    return mixer->client;
}

unsigned klangpult_alive(const Mixer *mixer)
{
    return atomic_load_explicit(&mixer->alive, memory_order_relaxed);
}

unsigned klangpult_sample_rate(const Mixer *mixer)
{
    return atomic_load_explicit(&mixer->sample_rate, memory_order_relaxed);
}

unsigned klangpult_buffer_size(const Mixer *mixer)
{
    return atomic_load_explicit(&mixer->buffer_size, memory_order_relaxed);
}

unsigned long long klangpult_xruns(const Mixer *mixer)
{
    return atomic_load_explicit(&mixer->xruns, memory_order_relaxed);
}

void klangpult_reset_xruns(Mixer *mixer)
{
    atomic_store_explicit(&mixer->xruns, 0, memory_order_relaxed);
}

void klangpult_set_channel(Mixer *mixer, unsigned index, float gain_db, float pan,
                           unsigned muted, unsigned solo)
{
    if (index >= MAX_CHANNELS || !strip_active(&mixer->channels[index]))
        return;
    float gain = powf(10.0f, gain_db / 20.0f);
    float left = gain * (1.0f - fmaxf(0.0f, pan));
    float right = gain * (1.0f + fminf(0.0f, pan));
    atomic_store_explicit(&mixer->channels[index].control, pack_channel(left, right, muted, solo),
                          memory_order_relaxed);
}

void klangpult_set_channel_eq(Mixer *mixer, unsigned index, const int values[EQ_CONTROL_COUNT])
{
    if (index < MAX_CHANNELS && strip_active(&mixer->channels[index]))
        eq_set(&mixer->input_eq[index], values);
}

void klangpult_set_master(Mixer *mixer, float gain_db, unsigned muted)
{
    float gain = powf(10.0f, gain_db / 20.0f);
    atomic_store_explicit(&mixer->master.control, pack_output(gain, muted), memory_order_relaxed);
}

void klangpult_set_output_routing(Mixer *mixer, unsigned index, float gain_db, unsigned muted,
                                 uint32_t inputs, uint32_t pre_inputs)
{
    if (index >= MAX_OUTPUTS || !strip_active(&mixer->outputs[index]))
        return;
    float gain = powf(10.0f, gain_db / 20.0f);
    atomic_store_explicit(&mixer->outputs[index].control, pack_output(gain, muted),
                          memory_order_relaxed);
    uint64_t routes = ((uint64_t)(pre_inputs & inputs) << 32) | inputs;
    atomic_store_explicit(&mixer->output_routes[index], routes, memory_order_relaxed);
}

void klangpult_set_output(Mixer *mixer, unsigned index, float gain_db, unsigned muted, uint32_t inputs)
{
    klangpult_set_output_routing(mixer, index, gain_db, muted, inputs, 0);
}

void klangpult_set_aux_send(Mixer *mixer, unsigned index, unsigned bus, float gain_db)
{
    if (index >= MAX_CHANNELS || bus >= AUX_COUNT || !strip_active(&mixer->channels[index]))
        return;
    float gain = gain_db <= -60.0f ? 0.0f : powf(10.0f, gain_db / 20.0f);
    atomic_store_explicit(&mixer->aux_sends[index].targets[bus], float_bits(gain), memory_order_relaxed);
}

void klangpult_set_output_send(Mixer *mixer, unsigned index, unsigned bus, float gain_db)
{
    if (bus >= AUX_COUNT || (index < MAX_OUTPUTS && !strip_active(&mixer->outputs[index])))
        return;
    AuxSends *sends = index == MAX_OUTPUTS ? &mixer->master_sends
                    : index < MAX_OUTPUTS ? &mixer->output_sends[index] : NULL;
    if (sends) {
        float gain = gain_db <= -60.0f ? 0.0f : powf(10.0f, gain_db / 20.0f);
        atomic_store_explicit(&sends->targets[bus], float_bits(gain), memory_order_relaxed);
    }
}

size_t klangpult_fx_size(void)
{
    return sizeof(FxShared);
}

int klangpult_bind_fx(Mixer *mixer, unsigned kind, unsigned index, int fd)
{
    Strip *strip = NULL;
    if (kind == 0 && index < MAX_CHANNELS && strip_active(&mixer->channels[index]))
        strip = &mixer->channels[index];
    else if (kind == 1 && index < MAX_OUTPUTS && strip_active(&mixer->outputs[index]))
        strip = &mixer->outputs[index];
    else if (kind == 2 && index < AUX_COUNT)
        strip = &mixer->aux[index];
    else if (kind == 3 && index == 0)
        strip = &mixer->master;
    if (!strip)
        return -1;
    FxShared *replacement = NULL;
    if (fd >= 0) {
        replacement = mmap(NULL, sizeof(*replacement), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
        if (replacement == MAP_FAILED)
            return -1;
    }
    replace_fx(strip, replacement);
    return 0;
}

void klangpult_set_aux(Mixer *mixer, unsigned bus, float gain_db, unsigned muted)
{
    if (bus >= AUX_COUNT)
        return;
    float gain = powf(10.0f, gain_db / 20.0f);
    atomic_store_explicit(&mixer->aux[bus].control, pack_output(gain, muted), memory_order_relaxed);
}

void klangpult_set_aux_plan(Mixer *mixer, uint64_t plan)
{
    atomic_store_explicit(&mixer->aux_plan, plan, memory_order_relaxed);
}

static void read_peaks(const atomic_uint peaks[SIDE_COUNT], float *destination)
{
    for (unsigned side = 0; side < SIDE_COUNT; ++side) {
        unsigned bits = atomic_load_explicit(&peaks[side], memory_order_relaxed);
        destination[side] = bits_float(bits);
    }
}

void klangpult_meters(const Mixer *mixer, float *channels, float *master, float *outputs)
{
    for (unsigned i = 0; i < MAX_CHANNELS; ++i) {
        if (strip_active(&mixer->channels[i]))
            read_peaks(mixer->channels[i].peaks, channels + i * SIDE_COUNT);
    }
    read_peaks(mixer->master.peaks, master);
    for (unsigned i = 0; i < MAX_OUTPUTS; ++i) {
        if (strip_active(&mixer->outputs[i]))
            read_peaks(mixer->outputs[i].peaks, outputs + i * SIDE_COUNT);
    }
}

void klangpult_pre_fader_meters(const Mixer *mixer, float *channels)
{
    for (unsigned i = 0; i < MAX_CHANNELS; ++i) {
        if (strip_active(&mixer->channels[i]))
            read_peaks(mixer->channels[i].pre_fader_peaks, channels + i * SIDE_COUNT);
    }
}

void klangpult_aux_meters(const Mixer *mixer, float *aux)
{
    for (unsigned bus = 0; bus < AUX_COUNT; ++bus)
        read_peaks(mixer->aux[bus].peaks, aux + bus * SIDE_COUNT);
}
