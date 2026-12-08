/* Adapt multi-effect VST3 bundles to Carla versions that select the first class. */
#define _GNU_SOURCE
#include "travesty/factory.h"

#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>

typedef bool (*ModuleEntryFn)(void *);
typedef bool (*ModuleExitFn)(void);
typedef struct v3_plugin_factory **(*FactoryFn)(void);

static void *module;
static ModuleExitFn exit_module;
static struct v3_plugin_factory **factory;
static struct v3_plugin_factory_2 **factory2;
static struct v3_plugin_factory_3 **factory3;
static int32_t *class_indices;
static int32_t class_count;
static struct v3_plugin_factory_3 *wrapper;

static uint32_t retain(void *self) { (void)self; return 2; }
static uint32_t release(void *self) { (void)self; return 1; }

static v3_result query(void *self, const v3_tuid id, void **object)
{
    *object = NULL;
    if ((factory3 && v3_tuid_match(id, v3_plugin_factory_3_iid)) ||
        (factory2 && v3_tuid_match(id, v3_plugin_factory_2_iid)) ||
        v3_tuid_match(id, v3_plugin_factory_iid) || v3_tuid_match(id, v3_funknown_iid)) {
        *object = self;
        return V3_OK;
    }
    return V3_NO_INTERFACE;
}

static v3_result factory_info(void *self, struct v3_factory_info *info)
{
    (void)self;
    return (*factory)->get_factory_info(factory, info);
}

static int32_t num_classes(void *self)
{
    (void)self;
    return class_count;
}

static v3_result class_info(void *self, int32_t index, struct v3_class_info *info)
{
    (void)self;
    if (index < 0 || index >= class_count)
        return V3_INVALID_ARG;
    return (*factory)->get_class_info(factory, class_indices[index], info);
}

static v3_result class_info_2(void *self, int32_t index, struct v3_class_info_2 *info)
{
    (void)self;
    if (!factory2 || index < 0 || index >= class_count)
        return V3_INVALID_ARG;
    return (*factory2)->get_class_info_2(factory2, class_indices[index], info);
}

static v3_result class_info_3(void *self, int32_t index, struct v3_class_info_3 *info)
{
    (void)self;
    if (!factory3 || index < 0 || index >= class_count)
        return V3_INVALID_ARG;
    return (*factory3)->get_class_info_utf16(factory3, class_indices[index], info);
}

static v3_result create(void *self, const v3_tuid id, const v3_tuid interface, void **instance)
{
    (void)self;
    return (*factory)->create_instance(factory, id, interface, instance);
}

static v3_result host_context(void *self, struct v3_funknown **host)
{
    (void)self;
    return factory3 ? (*factory3)->set_host_context(factory3, host) : V3_NOT_IMPLEMENTED;
}

static struct v3_plugin_factory_3 functions = {
    .query_interface = query, .ref = retain, .unref = release,
    .get_factory_info = factory_info, .num_classes = num_classes, .get_class_info = class_info,
    .create_instance = create, .get_class_info_2 = class_info_2, .get_class_info_utf16 = class_info_3,
    .set_host_context = host_context,
};

bool ModuleExit(void)
{
    free(class_indices);
    class_indices = NULL;
    class_count = 0;
    if (factory3)
        (*factory3)->unref(factory3);
    if (factory2)
        (*factory2)->unref(factory2);
    if (factory)
        (*factory)->unref(factory);
    factory = NULL;
    factory2 = NULL;
    factory3 = NULL;
    bool ok = !exit_module || exit_module();
    exit_module = NULL;
    if (module)
        dlclose(module);
    module = NULL;
    return ok;
}

static bool index_classes(const char *label)
{
    int32_t total = (*factory)->num_classes(factory);
    if (total < 1 || total > 65536)
        return false;
    class_indices = calloc((size_t)total, sizeof(*class_indices));
    if (!class_indices)
        return false;
    bool found = false;
    for (int32_t index = 0; index < total; ++index) {
        struct v3_class_info info = {0};
        if ((*factory)->get_class_info(factory, index, &info) != V3_OK)
            continue;
        if (strncmp(info.category, "Audio Module Class", sizeof(info.category)) == 0) {
            if (found || strncmp(info.name, label, sizeof(info.name)) != 0)
                continue;
            found = true;
        }
        class_indices[class_count++] = index;
    }
    return found;
}

bool ModuleEntry(void *handle)
{
    (void)handle;
    Dl_info own;
    char config[4096], filename[4096], label[256];
    if (!dladdr(&functions, &own))
        return false;
    int length = snprintf(config, sizeof(config), "%s.target", own.dli_fname);
    if (length < 0 || (size_t)length >= sizeof(config))
        return false;
    FILE *file = fopen(config, "r");
    if (!file)
        return false;
    bool valid = fgets(filename, sizeof(filename), file) && fgets(label, sizeof(label), file);
    fclose(file);
    if (!valid)
        return false;
    filename[strcspn(filename, "\n")] = '\0';
    label[strcspn(label, "\n")] = '\0';
    module = dlopen(filename, RTLD_LOCAL | RTLD_NOW);
    if (!module)
        return false;
    ModuleEntryFn entry = (ModuleEntryFn)dlsym(module, "ModuleEntry");
    FactoryFn get_factory = (FactoryFn)dlsym(module, "GetPluginFactory");
    if (!entry || !get_factory || !entry(module))
        goto fail;
    exit_module = (ModuleExitFn)dlsym(module, "ModuleExit");
    factory = get_factory();
    if (!factory || !index_classes(label))
        goto fail;
    (*factory)->query_interface(factory, v3_plugin_factory_2_iid, (void **)&factory2);
    (*factory)->query_interface(factory, v3_plugin_factory_3_iid, (void **)&factory3);
    wrapper = &functions;
    return true;
fail:
    ModuleExit();
    return false;
}

struct v3_plugin_factory_3 **GetPluginFactory(void)
{
    return &wrapper;
}
