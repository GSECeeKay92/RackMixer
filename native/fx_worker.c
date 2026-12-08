#define _POSIX_C_SOURCE 200809L
#include "fx_shared.h"

#include <stdbool.h>
#include <carla/CarlaHost.h>
#include <carla/CarlaUtils.h>
#include <carla/includes/CarlaNativePlugin.h>
#include <math.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

typedef struct {
    uint32_t frames;
    double rate;
    NativeTimeInfo time;
} HostState;

static volatile sig_atomic_t running = 1;

static void stop_worker(int signum)
{
    (void)signum;
    running = 0;
}

static uint32_t buffer_size(NativeHostHandle handle) { return ((HostState *)handle)->frames; }
static double sample_rate(NativeHostHandle handle) { return ((HostState *)handle)->rate; }
static const NativeTimeInfo *time_info(NativeHostHandle handle) { return &((HostState *)handle)->time; }
static bool is_offline(NativeHostHandle handle) { (void)handle; return false; }

static bool write_midi(NativeHostHandle handle, const NativeMidiEvent *event)
{
    (void)handle;
    (void)event;
    return false;
}

static intptr_t dispatch(NativeHostHandle handle, NativeHostDispatcherOpcode opcode, int32_t index,
                         intptr_t value, void *ptr, float opt)
{
    (void)handle;
    (void)opcode;
    (void)index;
    (void)value;
    (void)ptr;
    (void)opt;
    return 0;
}

static void fail(FxShared *shared, const char *message)
{
    snprintf(shared->error, sizeof(shared->error), "%s", message ? message : "Carla konnte das Plugin nicht laden.");
    atomic_store_explicit(&shared->status, FX_FAILED, memory_order_release);
}

static FxBlock *take_block(FxShared *shared)
{
    FxBlock *oldest = NULL;
    for (unsigned index = 0; index < FX_BLOCKS; ++index) {
        FxBlock *block = &shared->blocks[index];
        if (atomic_load_explicit(&block->state, memory_order_acquire) != FX_READY)
            continue;
        if (!oldest || (int32_t)(block->sequence - oldest->sequence) < 0)
            oldest = block;
    }
    if (oldest)
        atomic_store_explicit(&oldest->state, FX_PROCESSING, memory_order_relaxed);
    return oldest;
}

static void save_states(CarlaHostHandle api, int argc, char **argv)
{
    for (int index = 4; index < argc; index += 5) {
        const char *path = argv[index + 4];
        char temporary[4096];
        int size = snprintf(temporary, sizeof(temporary), "%s.%ld.carxs", path, (long)getpid());
        if (size < 0 || (size_t)size >= sizeof(temporary))
            continue;
        if (carla_save_plugin_state(api, (unsigned)(index - 4) / 5, temporary))
            rename(temporary, path);
        unlink(temporary);
    }
}

int main(int argc, char **argv)
{
    if (argc < 9 || (argc - 4) % 5)
        return 2;
    FxShared *shared = mmap(NULL, sizeof(*shared), PROT_READ | PROT_WRITE, MAP_SHARED, atoi(argv[1]), 0);
    if (shared == MAP_FAILED)
        return 2;
    signal(SIGTERM, stop_worker);
    signal(SIGINT, stop_worker);
    const pid_t parent = getppid();
    if (parent == 1) {
        munmap(shared, sizeof(*shared));
        return 2;
    }

    /* Use the same VST3 host as Carla discovery. */
    unsetenv("CARLA_DO_NOT_USE_JUCE_FOR_VST3");
    carla_juce_init();

    HostState clock = {.frames = (uint32_t)strtoul(argv[3], NULL, 10), .rate = atof(argv[2])};
    const char *resources = getenv("KLANGPULT_CARLA_RESOURCES");
    const char *binaries = getenv("KLANGPULT_CARLA_LIB");
    if (!resources)
        resources = "/usr/share/carla/resources";
    if (!binaries)
        binaries = "/usr/lib/carla";

    NativeHostDescriptor host = {
        .handle = &clock, .resourceDir = resources, .uiName = "TASCAM RackMixer",
        .get_buffer_size = buffer_size, .get_sample_rate = sample_rate,
        .is_offline = is_offline, .get_time_info = time_info, .write_midi_event = write_midi,
        .dispatcher = dispatch,
    };
    const NativePluginDescriptor *rack = carla_get_native_rack_plugin();
    NativePluginHandle instance = rack->instantiate(&host);
    if (!instance) {
        fail(shared, "Carla konnte die Effektkette nicht starten.");
        carla_juce_cleanup();
        munmap(shared, sizeof(*shared));
        return 1;
    }
    CarlaHostHandle api = carla_create_native_plugin_host_handle(rack, instance);
    int result = 1;
    if (!api) {
        fail(shared, "Carla konnte die Plugin-Schnittstelle nicht öffnen.");
        goto exit_rack;
    }
    carla_set_engine_option(api, ENGINE_OPTION_PATH_BINARIES, 0, binaries);
    carla_set_engine_option(api, ENGINE_OPTION_PATH_RESOURCES, 0, resources);
    carla_set_engine_option(api, ENGINE_OPTION_FORCE_STEREO, 1, NULL);
    for (int index = 4; index < argc; index += 5) {
        PluginType format = strcmp(argv[index], "vst3") == 0 ? PLUGIN_VST3 : PLUGIN_VST2;
        int64_t unique_id = strtoll(argv[index + 3], NULL, 10);
        if (!carla_add_plugin(api, BINARY_NATIVE, format, argv[index + 1], NULL, argv[index + 2],
                              unique_id, NULL, 0)) {
            fail(shared, carla_get_last_error(api));
            goto exit_api;
        }
        unsigned slot = (unsigned)(index - 4) / 5;
        const CarlaPortCountInfo *ports = carla_get_audio_port_count_info(api, slot);
        if (!ports || !ports->ins || !ports->outs || ports->ins > 2 || ports->outs > 2) {
            fail(shared, "Erwartet wird ein Mono- oder Stereo-Audioeffekt.");
            goto exit_api;
        }
        if (access(argv[index + 4], F_OK) == 0)
            carla_load_plugin_state(api, slot, argv[index + 4]);
        carla_set_active(api, slot, true);
    }

    rack->activate(instance);
    atomic_store_explicit(&shared->status, FX_RUNNING, memory_order_release);
    const struct timespec delay = {.tv_nsec = 250000};
    struct timespec last_idle = {0};
    while (running) {
        FxBlock *block = take_block(shared);
        if (block) {
            if (clock.rate != block->rate) {
                clock.rate = block->rate;
                rack->dispatcher(instance, NATIVE_PLUGIN_OPCODE_SAMPLE_RATE_CHANGED, 0, 0, NULL, (float)clock.rate);
            }
            if (clock.frames != block->frames) {
                clock.frames = block->frames;
                rack->dispatcher(instance, NATIVE_PLUGIN_OPCODE_BUFFER_SIZE_CHANGED, 0, clock.frames, NULL, 0.0f);
            }
            float *input[FX_SIDES] = {block->input[0], block->input[1]};
            float *output[FX_SIDES] = {block->output[0], block->output[1]};
            rack->process(instance, input, output, clock.frames, NULL, 0);
            for (unsigned side = 0; side < FX_SIDES; ++side)
                for (uint32_t frame = 0; frame < clock.frames; ++frame)
                    if (!isfinite(output[side][frame]))
                        output[side][frame] = 0.0f;
            clock.time.frame += clock.frames;
            atomic_store_explicit(&block->state, FX_DONE, memory_order_release);
        } else {
            nanosleep(&delay, NULL);
        }
        unsigned editor = atomic_exchange_explicit(&shared->show_editor, 0, memory_order_relaxed);
        if (editor)
            carla_show_custom_ui(api, editor - 1, true);
        if (atomic_exchange_explicit(&shared->save_request, 0, memory_order_relaxed)) {
            save_states(api, argc, argv);
            atomic_store_explicit(&shared->save_complete, 1, memory_order_release);
        }
        struct timespec now;
        clock_gettime(CLOCK_MONOTONIC, &now);
        if (now.tv_sec != last_idle.tv_sec || now.tv_nsec - last_idle.tv_nsec > 20000000) {
            if (getppid() != parent)
                break;
            rack->ui_idle(instance);
            carla_juce_idle();
            last_idle = now;
        }
    }
    save_states(api, argc, argv);
    rack->deactivate(instance);
    result = 0;
exit_api:
    carla_host_handle_free(api);
exit_rack:
    rack->cleanup(instance);
    carla_juce_cleanup();
    munmap(shared, sizeof(*shared));
    return result;
}
