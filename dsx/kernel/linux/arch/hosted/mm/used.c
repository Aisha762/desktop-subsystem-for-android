// SPDX-License-Identifier: GPL-2.0-only OR Apache-2.0
/*
 * Which pages are used, kept apart from the allocator's own records (CONFIG_HOSTED_TEST_PAGES_USED).
 *
 * A bit for each page of the kernel's memory says that it was allocated and not freed since. The kernel panics
 * where a page is allocated that is used, and where the host is about to be given the memory of one: the records
 * said that it was free, and they were wrong. With the bit is the number of the task that did that last. Pages
 * that the kernel took before there was an allocator have no bit, and none of them comes here but as it is freed.
 */

#include <linux/bitops.h>
#include <linux/init.h>
#include <linux/memblock.h>
#include <linux/mm.h>
#include <linux/numa.h>
#include <linux/panic.h>
#include <linux/sched.h>

#include <asm/host.h>
#include <asm/records.h>
#include <asm/refused.h>

static unsigned long *used __ro_after_init;
/* The task that allocated or freed each page last, and 0 for none. Only what is touched takes memory. */
static int *who __ro_after_init;
static unsigned long pages __ro_after_init;

void __init hosted_used_start(unsigned long count)
{
	unsigned long bits = PAGE_ALIGN(BITS_TO_LONGS(count) * sizeof(long));
	unsigned long all = bits + PAGE_ALIGN(count * sizeof(int));

	/*
	 * Far from what the host made ready for the start. Nobody had this memory before, so it is zeros, and
	 * clearing it would only have it take memory now.
	 */
	used = memblock_alloc_try_nid_raw(all, PAGE_SIZE, hosted_host->memory_size / 2,
					  MEMBLOCK_ALLOC_ACCESSIBLE, NUMA_NO_NODE);
	if (!used || !hosted_commit(__pa(used), all))
		return;
	who = (void *)used + bits;
	pages = count;
}

void hosted_used(struct page *page, unsigned int order, bool is)
{
	unsigned long pfn = page_to_pfn(page), end = min(pfn + (1UL << order), pages), at;

	for (at = pfn; at < end; at++) {
		if (!is)
			clear_bit(at, used);
		else if (test_and_set_bit(at, used))
			panic("hosted: page %#lx is allocated by %s[%d] with 2^%u from %#lx, and task %d has it since\n",
			      at, current->comm, task_pid_nr(current), order, pfn, READ_ONCE(who[at]));
		WRITE_ONCE(who[at], task_pid_nr(current));
	}
}

void hosted_used_goes(unsigned long pfn, unsigned int order, const char *whose)
{
	unsigned long end = min(pfn + (1UL << order), pages), at;

	for (at = pfn; at < end; at++)
		if (test_bit(at, used))
			panic("hosted: %s gives back page %#lx in 2^%u free ones from %#lx, and task %d uses it\n",
			      whose, at, order, pfn, READ_ONCE(who[at]));
}
