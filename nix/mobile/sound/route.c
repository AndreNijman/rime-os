/* rime-sound-route speaker|earpiece: asks rime-sound for the other output and waits until it is there.
 * ALSA's use case manager runs this inside PipeWire, and the shell runs it in the middle of a call, so it has to be quick. */
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

int main(int argc, char **argv)
{
	struct sockaddr_un address = { .sun_family = AF_UNIX, .sun_path = "/run/rime-sound/socket" };
	struct timeval limit = { .tv_sec = 5 };
	char answer[64];
	ssize_t length;
	int out;

	if (argc != 2 || (strcmp(argv[1], "speaker") && strcmp(argv[1], "earpiece"))) {
		fprintf(stderr, "usage: rime-sound-route speaker|earpiece\n");
		return 2;
	}
	out = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
	if (out < 0 || setsockopt(out, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof(limit)) ||
	    connect(out, (struct sockaddr *)&address, sizeof(address)) ||
	    write(out, argv[1], strlen(argv[1])) != (ssize_t)strlen(argv[1])) {
		perror("rime-sound-route");
		return 1;
	}
	length = read(out, answer, sizeof(answer));
	return length >= 3 && !memcmp(answer, "ok\n", 3) ? 0 : 1;
}
