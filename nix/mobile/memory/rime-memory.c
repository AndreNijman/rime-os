/*
 * rime-memory: closes the app that was left longest when the phone is really short of memory, before everything stands
 * still. docs/mobile/memory.md.
 *
 * It sleeps until the kernel says that programs had to wait for memory (300 ms in 2 s) and does nothing while enough is
 * left. labwc writes into each app's oom_score_adj how long ago it was in front (nix/mobile/labwc/last-used.patch): only
 * apps with 400 or more, so never the app in use, the shell or a service. Android is left to rime-android-rest.
 *
 * An app at work is spared: one that plays or records, holds off sleep, writes a file or keeps the processor busy. Only
 * with half as much left does one of those go, the one that loses the least, and the owner is told.
 *
 * rime-memory [MB]: what has to be available, 500 without it. RIME_MEMORY_WHO: the program that lists who plays, records
 * or holds off sleep. RIME_MEMORY_TOLD: the program that tells the shell.
 */
#define _GNU_SOURCE
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/pidfd.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define LEFT_LONGEST_FROM 400
#define APPS_FROM 200
#define LOOK_MS 400
#define MOST_PROGRAMS 4096

/* What is lost with the app, the least first */
enum { NOTHING, SOUND, WORK, SAVING, RECORDING, KINDS };
static const char *const kinds[KINDS] = { "idle", "playing", "working", "saving", "recording" };

struct program {
	pid_t pid, parent;
	int uid, score;             /* score 0: no app that may be closed */
	unsigned long long ticks, written;
	int doing;
	char where[256];            /* its cgroup */
};
static struct program all[MOST_PROGRAMS];
static int count;

static ssize_t look(const char *path, char *text, size_t size)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0)
		return -1;
	ssize_t got = read(fd, text, size - 1);
	close(fd);
	text[got > 0 ? got : 0] = 0;
	return got;
}

static ssize_t look_at(pid_t pid, const char *file, char *text, size_t size)
{
	char path[64];
	snprintf(path, sizeof path, "/proc/%d/%s", (int)pid, file);
	return look(path, text, size);
}

static long available(void)
{
	char text[4096];
	const char *at = look("/proc/meminfo", text, sizeof text) > 0 ? strstr(text, "MemAvailable:") : NULL;
	return at ? atol(at + 13) / 1024 : -1;
}

static int score_of(pid_t pid)
{
	char text[32];
	return look_at(pid, "oom_score_adj", text, sizeof text) > 0 ? atoi(text) : 0;
}

/* The time it has worked, not the kernel for it: a phone short of memory is busy in the kernel for everyone. */
static unsigned long long ticks_of(pid_t pid)
{
	char text[1024];
	unsigned long long user = 0;
	const char *at = look_at(pid, "stat", text, sizeof text) > 0 ? strrchr(text, ')') : NULL;
	if (at)
		sscanf(at + 1, " %*c %*d %*d %*d %*d %*d %*u %*u %*u %*u %*u %llu", &user);
	return user;
}

static unsigned long long written_by(pid_t pid)
{
	char text[512];
	const char *at = look_at(pid, "io", text, sizeof text) > 0 ? strstr(text, "\nwrite_bytes: ") : NULL;
	return at ? strtoull(at + 14, NULL, 10) : 0;
}

static void read_programs(void)
{
	DIR *folder = opendir("/proc");
	struct dirent *entry;
	count = 0;
	while (folder && count < MOST_PROGRAMS && (entry = readdir(folder))) {
		char text[2048];
		struct program *p = &all[count];
		if (!isdigit((unsigned char)entry->d_name[0]))
			continue;
		memset(p, 0, sizeof *p);
		p->pid = atoi(entry->d_name);
		if (look_at(p->pid, "status", text, sizeof text) <= 0 || strstr(text, "\nState:\tZ"))
			continue;
		const char *uid = strstr(text, "\nUid:"), *parent = strstr(text, "\nPPid:");
		if (!uid || !parent || (p->uid = atoi(uid + 5)) < 1000)
			continue;
		p->parent = atoi(parent + 6);
		if (look_at(p->pid, "cgroup", p->where, sizeof p->where) <= 0 || strstr(p->where, "lxc") || strstr(p->where, "waydroid"))
			continue;
		int score = score_of(p->pid);
		p->score = score >= APPS_FROM ? score : 0;
		p->ticks = ticks_of(p->pid);
		p->written = written_by(p->pid);
		count++;
	}
	if (folder)
		closedir(folder);
}

/*
 * The app that a program belongs to: the highest one above it with a mark, or itself. A program that an app starts gets the
 * mark the app has just then, and labwc changes only the app's own, so a helper's mark says nothing.
 */
static struct program *app_of(pid_t pid)
{
	struct program *app = NULL;
	for (int depth = 0; pid > 1 && depth < 32; depth++) {
		struct program *p = NULL;
		for (int i = 0; i < count && !p; i++)
			if (all[i].pid == pid)
				p = &all[i];
		if (!p)
			break;
		if (p->score)
			app = p;
		pid = p->parent;
	}
	return app;
}

static void doing(struct program *app, int what)
{
	if (app && app->doing < what)
		app->doing = what;
}

/* Runs a program as the owner, in the owner's session. It gets five seconds. */
static size_t as_owner(int uid, char *const args[], char *text, size_t size)
{
	int out[2];
	size_t got = 0;
	if (!args[0] || pipe2(out, O_CLOEXEC) < 0)
		return 0;
	pid_t child = fork();
	if (!child) {
		char folder[48], bus[80];
		snprintf(folder, sizeof folder, "/run/user/%d", uid);
		snprintf(bus, sizeof bus, "unix:path=%s/bus", folder);
		setpgid(0, 0);
		dup2(out[1], 1);
		if (setgroups(0, NULL) || setresgid(uid, uid, uid) || setresuid(uid, uid, uid))
			_exit(126);
		setenv("XDG_RUNTIME_DIR", folder, 1);
		setenv("DBUS_SESSION_BUS_ADDRESS", bus, 1);
		execv(args[0], args);
		_exit(127);
	}
	close(out[1]);
	struct timespec start, now;
	clock_gettime(CLOCK_MONOTONIC, &start);
	while (child > 0 && got < size - 1) {
		clock_gettime(CLOCK_MONOTONIC, &now);
		int left = 5000 - (int)((now.tv_sec - start.tv_sec) * 1000 + (now.tv_nsec - start.tv_nsec) / 1000000);
		struct pollfd more = { .fd = out[0], .events = POLLIN };
		if (left <= 0 || poll(&more, 1, left) <= 0)
			break;
		ssize_t n = read(out[0], text + got, size - 1 - got);
		if (n <= 0)
			break;
		got += n;
	}
	text[got] = 0;
	close(out[0]);
	if (child > 0) {
		kill(-child, SIGKILL);
		waitpid(child, NULL, 0);
	}
	return got;
}

/*
 * Lines of "<playing|working|saving|recording> <pid>" or "... app:<Flatpak's name for it>", and "done" as the last. Says
 * whether that came: short of memory, the programs that answer can be slow.
 */
static bool ask_who(int uid)
{
	bool done = !getenv("RIME_MEMORY_WHO");
	static char text[16384];
	char *args[] = { getenv("RIME_MEMORY_WHO"), NULL };
	as_owner(uid, args, text, sizeof text);
	for (char *next, *line = strtok_r(text, "\n", &next); line; line = strtok_r(NULL, "\n", &next)) {
		char what[16], who[200];
		done = done || !strcmp(line, "done");
		if (sscanf(line, "%15s %199s", what, who) != 2)
			continue;
		for (int kind = SOUND; kind < KINDS; kind++) {
			if (strcmp(what, kinds[kind]))
				continue;
			if (strncmp(who, "app:", 4)) {
				doing(app_of(atoi(who)), kind);
				continue;
			}
			for (int i = 0; i < count; i++)
				if (strstr(all[i].where, who + 4))
					doing(app_of(all[i].pid), kind);
		}
	}
	return done;
}

static struct program *choose(long left, long least)
{
	int uid = 0;
	read_programs();
	for (int i = 0; i < count; i++)
		if (all[i].score)
			uid = all[i].uid;
	if (!uid)
		return NULL;
	bool known = ask_who(uid);
	/* Not sure who is at work, and there is still some memory: ask again the next time programs wait. */
	if (!known && left >= least / 2)
		return NULL;
	nanosleep(&(struct timespec){ .tv_nsec = LOOK_MS * 1000000L }, NULL);
	/* What each app and its helpers did in that time, or longer */
	static unsigned long long ticks[MOST_PROGRAMS], written[MOST_PROGRAMS];
	memset(ticks, 0, sizeof ticks);
	memset(written, 0, sizeof written);
	for (int i = 0; i < count; i++) {
		struct program *app = app_of(all[i].pid);
		unsigned long long t = ticks_of(all[i].pid), w = written_by(all[i].pid);
		if (!app)
			continue;
		ticks[app - all] += t > all[i].ticks ? t - all[i].ticks : 0;
		written[app - all] += w > all[i].written ? w - all[i].written : 0;
	}
	struct program *found = NULL;
	for (int i = 0; i < count; i++) {
		struct program *p = &all[i];
		if (p->score < LEFT_LONGEST_FROM || app_of(p->pid) != p)
			continue;
		if (ticks[i] * 1000 / sysconf(_SC_CLK_TCK) >= LOOK_MS / 4)
			doing(p, WORK);
		if (written[i] >= 1 << 20)
			doing(p, SAVING);
		if (!found || p->doing < found->doing || (p->doing == found->doing && p->score > found->score))
			found = p;
	}
	if (found && found->doing && left >= least / 2)
		return NULL;
	return found;
}

/* Asks first. An app that is still there after a while is ended. */
static void close_app(const struct program *app, long left)
{
	char name[64] = "", number[16], none[64];
	int fd = pidfd_open(app->pid, 0);
	if (fd < 0)
		return;
	/* It may have come to the front meanwhile. */
	if (score_of(app->pid) < LEFT_LONGEST_FROM) {
		close(fd);
		return;
	}
	look_at(app->pid, "comm", name, sizeof name);
	name[strcspn(name, "\n")] = 0;
	printf("%ld MB left: closing %s, left longest (%s)\n", left, name, kinds[app->doing]);
	fflush(stdout);
	/* Told before it goes: the shell keeps the card of an app that did not close by itself. */
	snprintf(number, sizeof number, "%d", (int)app->pid);
	char *args[] = { getenv("RIME_MEMORY_TOLD"), number, (char *)kinds[app->doing], NULL };
	as_owner(app->uid, args, none, sizeof none);
	pidfd_send_signal(fd, SIGTERM, NULL, 0);
	struct pollfd gone = { .fd = fd, .events = POLLIN };
	if (poll(&gone, 1, app->doing ? 5000 : 2000) == 0) {
		pidfd_send_signal(fd, SIGKILL, NULL, 0);
		poll(&gone, 1, 2000);
	}
	close(fd);
}

int main(int argc, char **argv)
{
	const char want[] = "some 300000 2000000";
	long least = argc > 1 ? atol(argv[1]) : 500, left;
	/* Its own pages must be there when no others are to be had. */
	mlockall(MCL_CURRENT | MCL_FUTURE | MCL_ONFAULT);
	struct pollfd pressure = { .fd = open("/proc/pressure/memory", O_RDWR | O_NONBLOCK | O_CLOEXEC), .events = POLLPRI };
	if (pressure.fd < 0 || write(pressure.fd, want, sizeof want) < 0) {
		perror("the kernel can't say when memory is short");
		return 1;
	}
	for (;;) {
		if (poll(&pressure, 1, -1) < 0) {
			if (errno == EINTR)
				continue;
			return 1;
		}
		if (pressure.revents & POLLERR)
			return 1;
		left = available();
		if (left < 0 || left >= least)
			continue;
		struct program *app = choose(left, least);
		if (app)
			close_app(app, left);
		else
			sleep(5);
	}
}
