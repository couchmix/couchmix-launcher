/* Run under the amd64 guest's AArch64 game interpreter with player 1 connected. */
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

int main(void)
{
    int pad = open("/dev/couchmix-pads/event0", O_RDONLY);
    int null_fd = open("/dev/null", O_RDONLY);
    struct input_id id;
    struct input_absinfo axis;
    unsigned char bits[KEY_MAX / 8 + 1];
    char phys[64];

    assert(pad >= 0 && null_fd >= 0);
    assert(ioctl(pad, EVIOCGID, &id) == 0);
    assert(id.vendor == 0x045e && id.product == 0x028e);
    assert(ioctl(pad, EVIOCGPHYS(sizeof(phys)), phys) > 0);
    assert(strcmp(phys, "couchmix/pad0") == 0);
    assert(ioctl(pad, EVIOCGBIT(EV_KEY, sizeof(bits)), bits) > BTN_SOUTH / 8);
    assert(bits[BTN_SOUTH / 8] & (1u << (BTN_SOUTH % 8)));
    assert(ioctl(pad, EVIOCGABS(ABS_X), &axis) == 0 && axis.maximum > axis.minimum);
    assert(ioctl(null_fd, EVIOCGID, &id) == -1 && errno == ENOTTY);
    assert(ioctl(pad, _IOR('E', 0x02, char), &id) == -1 && errno == ENOTTY);
    int clock_id = 1; /* EVIOCSCLOCKID would change this fd's event clock. */
    assert(ioctl(pad, EVIOCSCLOCKID, &clock_id) == -1 && errno == ENOTTY);
    printf("PASS emulated evdev queries for %04x:%04x %s and unsupported ioctl checks\n",
           id.vendor, id.product, phys);
    close(null_fd);
    close(pad);
    return 0;
}
