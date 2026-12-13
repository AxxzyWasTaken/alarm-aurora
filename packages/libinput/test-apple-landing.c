// SPDX-License-Identifier: MIT
#include <assert.h>
#include "apple-landing.h"

int main(void)
{
	struct apple_landing s = {0};

	/* 120 x 80 mm. Ordinary strokes, a wide central thumb, a firm
	 * edge contact, and an explicit bypass must not start a hold. */
	assert(!apple_hold_landing(&s, 0, 1, 20, 120, 80, 2039, 600, 1, false));
	assert(!apple_hold_landing(&s, 0, 60, 40, 120, 80, 5214, 600, 1, false));
	assert(!apple_hold_landing(&s, 0, 118, 5, 120, 80, 2230, 600, 21, false));
	assert(!apple_hold_landing(&s, 0, 80, 78, 120, 80, 2698, 600, 2, true));

	/* A pressureless pad can still report width. A size-only report
	 * can enter the same hold without any approach measurement. */
	assert(apple_hold_landing(&s, 0, 1, 20, 120, 80, 2070, 300, 0, false));
	assert(!apple_hold_landing(&s, 9000, 1, 20, 120, 80, 2070, 300, 0, true));
	assert(!apple_hold_landing(&s, 0, 1, 20, 120, 80, 0, 1359, 1, false));
	assert(apple_hold_landing(&s, 0, 1, 20, 120, 80, 0, 1360, 1, false));
	assert(!apple_hold_landing(&s, 9000, 1, 20, 120, 80, 0, 1400, 12, false));

	/* A late palm label, button press or gesture peer returns the
	 * slot to the normal dispatcher, even before the deadline. */
	assert(apple_hold_landing(&s, 0, 110, 14, 120, 80, 2698, 600, 2, false));
	assert(apple_hold_landing(&s, 8000, 110, 14, 120, 80, 2200, 600, 1, false));
	assert(!apple_hold_landing(&s, 9000, 110, 14, 120, 80, 3394, 600, 3, true));
	assert(!s.pending);

	/* A stroke escapes immediately, backtracking noise does not. */
	assert(apple_hold_landing(&s, 10000, 60, 1, 120, 80, 2040, 600, 0, false));
	assert(!apple_hold_landing(&s, 18000, 60, 2.25, 120, 80, 2100, 600, 1, false));
	assert(apple_hold_landing(&s, 20000, 1, 40, 120, 80, 2272, 600, 1, false));
	assert(apple_hold_landing(&s, 28000, 0, 40, 120, 80, 2272, 600, 1, false));
	assert(apple_hold_landing(&s, 36000, 2.5, 40, 120, 80, 2272, 600, 1, false));
	assert(apple_hold_landing(&s, 51999, 2.5, 40, 120, 80, 2272, 600, 1, false));
	assert(!apple_hold_landing(&s, 52000, 2.5, 40, 120, 80, 2272, 600, 1, false));
	assert(!s.pending);
}
