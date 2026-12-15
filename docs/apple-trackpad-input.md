# Apple laptop trackpad input

The [Aurora kernel driver](https://github.com/aurora-silicon/linux/pull/6060) reports contacts through evdev. The [libinput package](../packages/libinput/) decides which contacts can point, tap or participate in a gesture. Its Apple patches leave pointer acceleration and scroll scaling alone.

## How pad geometry affects a landing

On internal Apple pads, libinput measures each position in millimetres from the pad's minimum coordinates. It assumes the pad is centered under the keyboard. The central span stays 95 mm wide (five nominal key pitches) as the pad gets wider. Broad, light contacts outside that span or within 10 mm of an edge receive extra scrutiny. These distances are provisional. Position alone cannot suppress a finger. A finger with a wide tool reading can be delayed even when its contact patch is small.

A landing may wait up to 32 ms of incoming reports for a palm label. A directed stroke, nearby active finger or button press can bypass the wait. During typing, a wide tool that starts light in the hand zone waits for typing to stop before a fresh stroke can resume pointing. A confirmed palm stays suppressed through lift. Turning off disable-while-typing disables the typing guard.

The position ranges must describe the active surface. Trackpad26 currently advertises a fixed 160 × 100 mm range. If the real pad is smaller, the edge bands can fall partly outside it.

The soft width and touch checks use independent size resolutions where available (10.2 mm tool and 13.6 mm touch). Identical metric tool and touch samples count only as touch size. An axis without units retains its raw limit (2040 tool or 1360 touch). Pad width and position resolution alone do not tell us the scale of the contact.

## For compositors

Use the public libinput events for a different pointer curve or for kinetic scrolling. A compositor already receiving these events needs no second connection to the pad.

- For `LIBINPUT_EVENT_POINTER_MOTION`, read `libinput_event_pointer_get_dx_unaccelerated()` and `libinput_event_pointer_get_dy_unaccelerated()` together with `libinput_event_pointer_get_time_usec()`. Both deltas use the pad's X resolution. They describe motion accepted for pointing, after contact and gesture decisions. Apply a custom curve once, starting from those deltas.
- For `LIBINPUT_EVENT_POINTER_SCROLL_FINGER`, check `libinput_event_pointer_has_axis()` and read `libinput_event_pointer_get_scroll_value()` on each present axis. Track time and the end of each axis separately. A zero value ends scrolling on that axis. Preserve the source and stop events when forwarding to clients so the component handling momentum knows when to start. Avoid adding inertia in two places.
- With hold gestures enabled, a `LIBINPUT_EVENT_GESTURE_HOLD_BEGIN` can stop momentum when fingers come to rest. Pointer motion and a new scroll can also interrupt it.

## For contact analysis and input drivers

Read the touchpad's evdev node with seat access. Use `EVIOCSCLOCKID` with `CLOCK_MONOTONIC` for timing. Accumulate changed fields per `ABS_MT_SLOT` and process the complete frame at `SYN_REPORT`. Use `ABS_MT_TRACKING_ID` to track a contact until release (`-1`) or replacement. Clear motion history on replacement. If events are lost (`SYN_DROPPED`), resynchronize the slots with libevdev and discard pending motion.

| Signal | Interpretation |
| --- | --- |
| `ABS_MT_POSITION_X`, `ABS_MT_POSITION_Y` | Read each axis resolution with `EVIOCGABS`. Divide position deltas by the corresponding positive resolution for millimetres. |
| `ABS_MT_TOUCH_MAJOR`, `ABS_MT_TOUCH_MINOR` | Size of the contact. |
| `ABS_MT_WIDTH_MAJOR`, `ABS_MT_WIDTH_MINOR` | Tool size where independently measured. |
| `ABS_MT_ORIENTATION`, `ABS_MT_PRESSURE` | Optional orientation and force. Force is distinct from contact size. |
| `ABS_MT_TOOL_TYPE` | A late `MT_TOOL_PALM` can arrive on an existing contact. A finger label alone gives no guarantee of intent. |
| `BTN_LEFT` | Pad button state. A libinput tap can generate a desktop click without this event. |

Capability bits alone cannot establish that a field carries independent measurements. Standard SPI and MTP reports provide both sizes, orientation and force. C1FE omits orientation and force. Trackpad26 repeats contact size in the width axes. The other `0x5a` decoder reports contact size and force, leaves width and orientation unused and reports contacts as fingers. Account for these differences before comparing thresholds. Only convert size to physical units when a valid resolution is available.

Evdev timestamps give input event time. These formats have no common evdev interface for controller timestamps, raw class numbers or hover distance. The public libinput pointer API exposes the resulting motion and gestures. It does not expose the pad's individual slots to desktop applications.
