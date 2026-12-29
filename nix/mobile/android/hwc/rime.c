/* hwcomposer.rime.so: Waydroid's own screen library (hwcomposer.waydroid.so), without one fault.
 *
 * When another app comes to the front, Waydroid copies the last picture of each app behind it. It finds that picture through
 * a pointer it has just freed (with persist.waydroid.use_subsurface, hwc_set clears buffer_map first), so the size of the
 * copy can be any number. The compositor refuses such a picture and ends the connection, and with it goes every Android
 * window until Android is started again. This happened on the 7a on 2026-12-29.
 *
 * The copy isn't needed: a compositor keeps the picture a window last gave it, whatever Waydroid does with its own hold on
 * it. Leaving it out also saves reading a whole screen back from the GPU at each change of app.
 *
 * Waydroid's library is this one's only dependency. Android finds Waydroid's entry point through it, and Waydroid's call
 * to this function comes here, because the library that was asked for is searched first.
 */
struct display;
struct window;

/* void snapshot_inactive_app_window(struct display *, struct window *), in C++ */
void _Z28snapshot_inactive_app_windowP7displayP6window(struct display *display, struct window *window)
{
    (void)display;
    (void)window;
}
