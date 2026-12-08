CC ?= cc
CFLAGS ?= -O2
JACK_CFLAGS ?= $(shell pkg-config --cflags jack 2>/dev/null)
JACK_LIBS ?= -ljack
CARLA_CPPFLAGS ?= -I/usr/include/carla -I/usr/include/carla/includes
CARLA_LIBS ?= -L/usr/lib/carla -l:libcarla_host-plugin.so

all: libklangpult.so fx-worker vst3-bundle.so

libklangpult.so: mixer.c equalizer.c equalizer.h fx_shared.h
	$(CC) $(CPPFLAGS) $(CFLAGS) $(JACK_CFLAGS) -std=c11 -Wall -Wextra -Wpedantic -fPIC -shared $(LDFLAGS) -Wl,-z,defs -o $@ mixer.c equalizer.c $(JACK_LIBS) -lm

fx-worker: fx_worker.c fx_shared.h
	$(CC) $(CPPFLAGS) $(CFLAGS) $(CARLA_CPPFLAGS) -std=c11 -Wall -Wextra $(LDFLAGS) -Wl,-rpath,/usr/lib/carla -o $@ $< $(CARLA_LIBS)

vst3-bundle.so: vst3_bundle.c travesty/base.h travesty/factory.h
	$(CC) $(CPPFLAGS) $(CFLAGS) -std=c11 -Wall -Wextra -fms-extensions -fPIC -shared $(LDFLAGS) -o $@ $< -ldl

.PHONY: all clean
clean:
	$(RM) libklangpult.so fx-worker vst3-bundle.so
