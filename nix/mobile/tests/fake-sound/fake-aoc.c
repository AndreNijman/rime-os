// SPDX-License-Identifier: GPL-2.0
/* The audio processor, as far as rime-sound looks at it: online. */
#include <linux/module.h>
#include <linux/platform_device.h>

static ssize_t services_show(struct device *dev, struct device_attribute *attr, char *text)
{
	return sysfs_emit(text, "Services : 73\n");
}
static DEVICE_ATTR_RO(services);
static struct platform_device *aoc;

static int __init fake_aoc_init(void)
{
	aoc = platform_device_register_simple("181d0000.aoc", PLATFORM_DEVID_NONE, NULL, 0);
	return PTR_ERR_OR_ZERO(aoc) ?: device_create_file(&aoc->dev, &dev_attr_services);
}
module_init(fake_aoc_init);
MODULE_DESCRIPTION("Stand-in for the Pixel's audio processor");
MODULE_LICENSE("GPL");
