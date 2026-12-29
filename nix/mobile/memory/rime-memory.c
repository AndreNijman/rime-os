/*
 * rime-memory: ends the app that was left longest when the phone is really short of memory, before everything stands still.
 *
 * It sleeps until the kernel says that programs had to wait for memory (300 ms in 2 s) and does nothing while enough is
 * left. labwc writes into each app's oom_score_adj how long ago it was in front (nix/mobile/labwc/last-used.patch): only
 * apps with 400 or more, so never the app in use, the shell or a service. Android is left to rime-android-rest.
 *
 * rime-memory [MB]: what has to be available, 500 without it.
 */
#define _GNU_SOURCE
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/pidfd.h>
#include <time.h>
#include <unistd.h>

#define LEFT_LONGEST_FROM 400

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

static long field(const char *text, const char *name)
{
	const char *at = strstr(text, name);
	return at ? atol(at + strlen(name)) / 1024 : -1;
}

static int short_of_memory(long least, long *left)
{
	char text[4096];
	if (look("/proc/meminfo", text, sizeof text) <= 0)
		return 0;
	*left = field(text, "MemAvailable:");
	return *left >= 0 && *left < least;
}

/* The app with the highest score, or 0 */
static pid_t left_longest(void)
{
	DIR *all = opendir("/proc");
	struct dirent *entry;
	pid_t found = 0;
	int most = LEFT_LONGEST_FROM - 1;
	while (all && (entry = readdir(all))) {
		char path[64], text[2048];
		if (!isdigit((unsigned char)entry->d_name[0]))
			continue;
		snprintf(path, sizeof path, "/proc/%.20s/oom_score_adj", entry->d_name);
		if (look(path, text, sizeof text) <= 0 || atoi(text) <= most)
			continue;
		int score = atoi(text);
		snprintf(path, sizeof path, "/proc/%.20s/status", entry->d_name);
		const char *uid = look(path, text, sizeof text) > 0 ? strstr(text, "\nUid:") : NULL;
		if (!uid || atol(uid + 5) < 1000 || strstr(text, "\nState:\tZ"))
			continue;
		snprintf(path, sizeof path, "/proc/%.20s/cgroup", entry->d_name);
		if (look(path, text, sizeof text) <= 0 || strstr(text, "lxc") || strstr(text, "waydroid"))
			continue;
		most = score;
		found = atoi(entry->d_name);
	}
	if (all)
		closedir(all);
	return found;
}

/* Asks first. An app that is still there after two seconds is ended. */
static void end_app(pid_t pid, long left)
{
	char path[64], name[64] = "";
	int fd = pidfd_open(pid, 0);
	if (fd < 0)
		return;
	snprintf(path, sizeof path, "/proc/%d/comm", (int)pid);
	look(path, name, sizeof name);
	name[strcspn(name, "\n")] = 0;
	printf("%ld MB left: closing %s, the app left longest\n", left, name);
	fflush(stdout);
	pidfd_send_signal(fd, SIGTERM, NULL, 0);
	struct pollfd gone = { .fd = fd, .events = POLLIN };
	if (poll(&gone, 1, 2000) == 0) {
		pidfd_send_signal(fd, SIGKILL, NULL, 0);
		poll(&gone, 1, 2000);
	}
	close(fd);
}

int main(int argc, char **argv)
{
	const char want[] = "some 300000 2000000";
	long least = argc > 1 ? atol(argv[1]) : 500, left = 0;
	/* Its own pages must be there when no others are to be had. */
	mlockall(MCL_CURRENT | MCL_FUTURE);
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
		if (!short_of_memory(least, &left))
			continue;
		pid_t pid = left_longest();
		if (pid)
			end_app(pid, left);
		else
			sleep(5);
	}
}
