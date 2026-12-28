/*
 * rime-inhibit-bridge: org.freedesktop.PowerManagement.Inhibit on the session bus, held as logind idle inhibitors.
 *
 * Chromium asks this service to keep the machine awake while a call is connected or a page plays sound, and asks
 * nobody if the name has no owner when it looks. A phone going back to sleep listens to logind. Each request becomes one logind
 * inhibitor, dropped when it is released or when its owner leaves the bus.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <systemd/sd-bus.h>
#include <systemd/sd-daemon.h>
#include <unistd.h>

#define MAX_HELD 64

struct held {
    uint32_t cookie; /* 0: free */
    int fd;
    char *owner;
};

static struct held table[MAX_HELD];
static uint32_t last_cookie;
static sd_bus *system_bus;

static void drop(struct held *h) {
    close(h->fd);
    free(h->owner);
    *h = (struct held){0};
}

static int on_inhibit(sd_bus_message *m, void *data, sd_bus_error *error) {
    const char *app, *reason, *owner = sd_bus_message_get_sender(m);
    sd_bus_message *reply = NULL;
    struct held *slot = NULL;
    int r, fd;

    if ((r = sd_bus_message_read(m, "ss", &app, &reason)) < 0) return r;
    if (!owner) return -EINVAL;
    for (size_t i = 0; i < MAX_HELD && !slot; i++)
        if (!table[i].cookie) slot = &table[i];
    if (!slot) return sd_bus_error_set(error, SD_BUS_ERROR_LIMITS_EXCEEDED, "too many inhibitors");

    r = sd_bus_call_method(system_bus, "org.freedesktop.login1", "/org/freedesktop/login1",
                           "org.freedesktop.login1.Manager", "Inhibit", error, &reply, "ssss", "idle", app, reason,
                           "block");
    if (r < 0) return r;
    if ((r = sd_bus_message_read(reply, "h", &fd)) >= 0) {
        fd = fcntl(fd, F_DUPFD_CLOEXEC, 3); /* the reply owns the original */
        r = fd < 0 ? -errno : 0;
    }
    sd_bus_message_unref(reply);
    if (r < 0) return r;

    char *copy = strdup(owner);
    if (!copy) {
        close(fd);
        return -ENOMEM;
    }
    if (++last_cookie == 0) last_cookie = 1;
    *slot = (struct held){.cookie = last_cookie, .fd = fd, .owner = copy};
    return sd_bus_reply_method_return(m, "u", slot->cookie);
}

static int on_uninhibit(sd_bus_message *m, void *data, sd_bus_error *error) {
    const char *owner = sd_bus_message_get_sender(m);
    uint32_t cookie;
    int r = sd_bus_message_read(m, "u", &cookie);
    if (r < 0) return r;
    for (size_t i = 0; i < MAX_HELD; i++)
        if (cookie && table[i].cookie == cookie && owner && !strcmp(owner, table[i].owner)) {
            drop(&table[i]);
            return sd_bus_reply_method_return(m, "");
        }
    return sd_bus_error_set(error, SD_BUS_ERROR_INVALID_ARGS, "no such inhibitor of yours");
}

static int on_has_inhibit(sd_bus_message *m, void *data, sd_bus_error *error) {
    int any = 0;
    for (size_t i = 0; i < MAX_HELD; i++) any |= table[i].cookie != 0;
    return sd_bus_reply_method_return(m, "b", any);
}

/* A browser that crashes in a call must not keep the phone awake. */
static int on_owner_changed(sd_bus_message *m, void *data, sd_bus_error *error) {
    const char *name, *before, *after;
    if (sd_bus_message_read(m, "sss", &name, &before, &after) < 0 || *after) return 0;
    for (size_t i = 0; i < MAX_HELD; i++)
        if (table[i].cookie && !strcmp(table[i].owner, name)) drop(&table[i]);
    return 0;
}

static const sd_bus_vtable vtable[] = {
    SD_BUS_VTABLE_START(0),
    SD_BUS_METHOD("Inhibit", "ss", "u", on_inhibit, SD_BUS_VTABLE_UNPRIVILEGED),
    SD_BUS_METHOD("UnInhibit", "u", "", on_uninhibit, SD_BUS_VTABLE_UNPRIVILEGED),
    SD_BUS_METHOD("HasInhibit", "", "b", on_has_inhibit, SD_BUS_VTABLE_UNPRIVILEGED),
    SD_BUS_VTABLE_END,
};

int main(void) {
    sd_bus *bus = NULL;
    int r;

    if ((r = sd_bus_open_system(&system_bus)) < 0 || (r = sd_bus_open_user(&bus)) < 0 ||
        (r = sd_bus_add_object_vtable(bus, NULL, "/org/freedesktop/PowerManagement/Inhibit",
                                      "org.freedesktop.PowerManagement.Inhibit", vtable, NULL)) < 0 ||
        (r = sd_bus_match_signal(bus, NULL, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                 "NameOwnerChanged", on_owner_changed, NULL)) < 0 ||
        (r = sd_bus_request_name(bus, "org.freedesktop.PowerManagement", 0)) < 0) {
        fprintf(stderr, "rime-inhibit-bridge: cannot start: %s\n", strerror(-r));
        return 1;
    }
    sd_notify(0, "READY=1");

    while ((r = sd_bus_process(bus, NULL)) >= 0)
        if (r == 0 && (r = sd_bus_wait(bus, UINT64_MAX)) < 0 && r != -EINTR) break;
    fprintf(stderr, "rime-inhibit-bridge: %s\n", strerror(-r));
    return 1;
}
