/* Scheduler wake latency under load.
 *
 *   wakelat <seconds> <period_us> <timer threads> <busy threads>
 *
 * Each timer thread sleeps to absolute deadlines and records how late it woke, on
 * CLOCK_MONOTONIC. The next deadline follows from the last deadline, not from the wake-up,
 * so one long stall is charged to every period it covered. Busy threads spin at the same
 * priority, so the numbers show how the scheduler treats a sleeper among CPU hogs.
 *
 * Prints "<wake time ns> <latency ns>" per wake-up after the run, ordered per thread, and
 * "lost <n>" for wake-ups that did not fit the buffer.
 */
#define _GNU_SOURCE
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

struct sample { int64_t at, late; };
struct timer { pthread_t thread; struct sample *samples; size_t count, room, lost; int64_t offset; };

static int64_t start_ns, end_ns, period_ns;
static atomic_int stop;

static int64_t now_ns(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec * INT64_C(1000000000) + ts.tv_nsec;
}

static void *timer_main(void *arg)
{
	struct timer *t = arg;
	for (int64_t due = start_ns + t->offset; due < end_ns; due += period_ns) {
		struct timespec ts = { due / 1000000000, due % 1000000000 };
		while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL))
			;
		int64_t at = now_ns();
		if (t->count == t->room)
			t->lost++;
		else
			t->samples[t->count++] = (struct sample){ at, at - due };
	}
	return NULL;
}

static void *busy_main(void *arg)
{
	volatile uint64_t x = (uintptr_t)arg;
	while (!atomic_load_explicit(&stop, memory_order_relaxed))
		for (int i = 0; i < 4096; i++)
			x = x * 6364136223846793005u + 1;
	return NULL;
}

int main(int argc, char **argv)
{
	if (argc != 5) {
		fprintf(stderr, "usage: wakelat <seconds> <period_us> <timer threads> <busy threads>\n");
		return 2;
	}
	double seconds = atof(argv[1]);
	period_ns = atoll(argv[2]) * 1000;
	int timers = atoi(argv[3]), busy = atoi(argv[4]);
	if (seconds <= 0 || seconds > 600 || period_ns < 100000 || timers < 1 || timers > 64 || busy < 0 || busy > 1024) {
		fprintf(stderr, "wakelat: argument out of range\n");
		return 2;
	}

	pthread_t *hogs = calloc(busy + 1, sizeof(*hogs));
	struct timer *t = calloc(timers, sizeof(*t));
	if (!hogs || !t)
		return 1;
	size_t room = (size_t)(seconds * 1e9 / period_ns) + 2;
	for (int i = 0; i < timers; i++) {
		t[i].room = room;
		t[i].offset = period_ns * i / timers;
		t[i].samples = malloc(room * sizeof(struct sample));
		if (!t[i].samples)
			return 1;
		for (size_t j = 0; j < room; j++) /* fault the pages in before the clock starts */
			t[i].samples[j] = (struct sample){ 1, 1 };
	}
	for (int i = 0; i < busy; i++)
		if (pthread_create(&hogs[i], NULL, busy_main, (void *)(uintptr_t)(i + 1)))
			return 1;
	start_ns = now_ns() + 100000000;
	end_ns = start_ns + (int64_t)(seconds * 1e9);
	for (int i = 0; i < timers; i++)
		if (pthread_create(&t[i].thread, NULL, timer_main, &t[i]))
			return 1;
	for (int i = 0; i < timers; i++)
		pthread_join(t[i].thread, NULL);
	atomic_store(&stop, 1);
	for (int i = 0; i < busy; i++)
		pthread_join(hogs[i], NULL);

	size_t lost = 0;
	for (int i = 0; i < timers; i++) {
		for (size_t j = 0; j < t[i].count; j++)
			printf("%lld %lld\n", (long long)t[i].samples[j].at, (long long)t[i].samples[j].late);
		lost += t[i].lost;
	}
	printf("lost %zu\n", lost);
	return ferror(stdout) || fflush(stdout) ? 1 : 0;
}
