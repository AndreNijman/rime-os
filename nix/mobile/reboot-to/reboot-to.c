// reboot-to MODE: restart now and hand the bootloader a word, such as "bootloader" for fastboot.
//
// BusyBox's reboot takes no word, and on the Pixel 7a a restart without one can hang. The kernel puts the word where
// the bootloader looks (the nvmem-reboot-mode driver), so a kernel without that driver restarts without it.
// Nothing is unmounted: use it where no file system is in use. No C library, so that any machine can cross-compile it.
#include <linux/reboot.h>
#include <asm/unistd.h>

static long syscall4(long number, long a, long b, long c, long d) {
  register long x8 __asm__("x8") = number;
  register long x0 __asm__("x0") = a;
  register long x1 __asm__("x1") = b;
  register long x2 __asm__("x2") = c;
  register long x3 __asm__("x3") = d;
  __asm__ volatile("svc 0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3) : "memory", "cc");
  return x0;
}

static void complain(const char *text) {
  long size = 0;
  while (text[size]) size++;
  syscall4(__NR_write, 2, (long)text, size, 0);
}

__attribute__((used)) static void start(long *stack) {
  char **argv = (char **)(stack + 1);
  if (stack[0] != 2 || !argv[1][0] || argv[1][0] == '-') {
    complain("usage: reboot-to MODE (bootloader starts fastboot)\n");
    syscall4(__NR_exit, 2, 0, 0, 0);
  }
  syscall4(__NR_sync, 0, 0, 0, 0);
  syscall4(__NR_reboot, LINUX_REBOOT_MAGIC1, LINUX_REBOOT_MAGIC2, LINUX_REBOOT_CMD_RESTART2, (long)argv[1]);
  complain("reboot-to: the kernel refused\n");
  syscall4(__NR_exit, 1, 0, 0, 0);
}

__asm__(".globl _start\n_start:\n  mov x0, sp\n  b start\n");
