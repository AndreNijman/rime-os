// SPDX-License-Identifier: GPL-2.0
/* The amplifiers' codec driver, as far as rime-sound looks at it. */
#include <linux/module.h>

static bool boost_en = true;
module_param(boost_en, bool, 0644);
MODULE_DESCRIPTION("Stand-in for the CS35L41 driver");
MODULE_LICENSE("GPL");
