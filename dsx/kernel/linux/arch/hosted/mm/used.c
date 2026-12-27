// SPDX-License-Identifier: GPL-2.0-only OR Apache-2.0
/*
 * Which pages are used, kept apart from the allocator's own records (CONFIG_HOSTED_TEST_PAGES_USED).
 *
 * A bit for each page of the kernel's memory says that it was allocated and not freed since. The kernel panics
 * where a page is allocated that is used, and where the host is about to be given the memory of one: the records
 * said that it was free, and they were wrong. With the bit is who allocated or freed the page last, and from
 * where. Pages that the kernel took before there was an allocator have no bit, and none of them comes here but
 * as it is freed.
 *
 * Where a list is wrong whose entries are in the records of pages, all of that is said of the pages at the wrong
 * place, with where the kernel was, before it ends.
 */

#include <linux/bitops.h>
#include <linux/init.h>
#include <linux/list.h>
#include <linux/memblock.h>
#include <linux/mm.h>
#include <linux/numa.h>
#include <linux/panic.h>
#include <linux/sched.h>
#include <linux/sched/debug.h>
#include <linux/stacktrace.h>

#include <asm/host.h>
#include <asm/records.h>
#include <asm/refused.h>
#include <asm/sections.h>

static unsigned long *used __ro_after_init;
/* Who allocated or freed each page last. Only what is touched takes memory. */
struct last {
	/* The task, or 0 for none. */
	int task;
	/* The places it was in, innermost first, from the beginning of the kernel. */
	u32 from[7];
};
static struct last *who __ro_after_init;
static unsigned long pages __ro_after_init;

void __init hosted_used_start(unsigned long count)
{
	unsigned long bits = PAGE_ALIGN(BITS_TO_LONGS(count) * sizeof(long));
	unsigned long all = bits + PAGE_ALIGN(count * sizeof(*who));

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

/* What the first places are of: the walk, this file and the allocator's hook. */
#define OWN_PLACES	3

struct places {
	unsigned int seen;
	struct last last;
};

static bool keep_place(void *of, unsigned long address)
{
	struct places *it = of;
	unsigned int at = it->seen++;

	if (at < OWN_PLACES)
		return true;
	if (at - OWN_PLACES == ARRAY_SIZE(it->last.from))
		return false;
	it->last.from[at - OWN_PLACES] = address - (unsigned long)_text;
	return true;
}

/* All that is known of the page at `pfn`. */
static void tell(const char *which, unsigned long pfn)
{
	const struct page *page = pfn_to_page(pfn);
	unsigned int at;

	pr_emerg("hosted: %s is page %#lx, which is %s: type %#x, order or private %#lx, %d users, flags %#lx, between %px and %px\n",
		 which, pfn, test_bit(pfn, used) ? "allocated" : "free", READ_ONCE(page->page_type),
		 page_private(page), page_ref_count(page), page->flags.f, page->lru.prev, page->lru.next);
	pr_emerg("hosted:   task %d did that, from", who[pfn].task);
	for (at = 0; at < ARRAY_SIZE(who[pfn].from) && who[pfn].from[at]; at++)
		pr_cont(" vmlinux+%#x", who[pfn].from[at]);
	pr_cont("\n");
}

void hosted_used(struct page *page, unsigned int order, bool is)
{
	unsigned long pfn = page_to_pfn(page), end = min(pfn + (1UL << order), pages), at;
	struct places now = { .last.task = task_pid_nr(current) };

	if (pfn < end)
		arch_stack_walk(keep_place, &now, current, NULL);
	for (at = pfn; at < end; at++) {
		if (!is) {
			clear_bit(at, used);
		} else if (test_and_set_bit(at, used)) {
			tell("what is allocated once more", at);
			show_stack(NULL, NULL, KERN_EMERG);
			panic("hosted: page %#lx is allocated by %s[%d] with 2^%u from %#lx, and task %d has it since\n",
			      at, current->comm, task_pid_nr(current), order, pfn, who[at].task);
		}
		who[at] = now.last;
	}
}

void hosted_used_goes(unsigned long pfn, unsigned int order, const char *whose)
{
	unsigned long end = min(pfn + (1UL << order), pages), at;

	for (at = pfn; at < end; at++) {
		if (!test_bit(at, used))
			continue;
		tell("what goes back", at);
		show_stack(NULL, NULL, KERN_EMERG);
		panic("hosted: %s gives back page %#lx in 2^%u free ones from %#lx, and task %d uses it\n",
		      whose, at, order, pfn, who[at].task);
	}
}

/* Whether `entry` is in the record of a page, whose number is in `pfn` then. */
static bool in_record(const struct list_head *entry, unsigned long *pfn)
{
	unsigned long at = (unsigned long)entry - (unsigned long)vmemmap;

	*pfn = at / sizeof(struct page);
	return *pfn < pages && at % sizeof(struct page) == offsetof(struct page, lru);
}

static void tell_entry(const char *which, const struct list_head *entry)
{
	unsigned long pfn;

	if (in_record(entry, &pfn))
		tell(which, pfn);
	else
		pr_emerg("hosted: %s is at %px, in no record of a page\n", which, entry);
}

/*
 * `entry` is on a list of pages, between `prev` and `next` as it says itself or as who puts it there says. The two
 * are read only where they are in records, which can be read wherever they are, or where they agree.
 */
static void look_around(const struct list_head *entry, const struct list_head *prev,
			const struct list_head *next, bool is_there)
{
	const struct list_head *after, *before;
	unsigned long pfn;

	if (!pages || !in_record(entry, &pfn))
		return;
	after = in_record(prev, &pfn) ? READ_ONCE(prev->next) : NULL;
	before = in_record(next, &pfn) ? READ_ONCE(next->prev) : NULL;
	if ((!after || after == (is_there ? entry : next)) && (!before || before == (is_there ? entry : prev)))
		return;
	tell_entry("the entry", entry);
	tell_entry("the one before it", prev);
	tell_entry("the one after it", next);
	if (after)
		tell_entry("what comes after the one before it", after);
	if (before)
		tell_entry("what comes before the one after it", before);
	show_stack(NULL, NULL, KERN_EMERG);
}

/* Every list asks these before it is changed (--wrap in the Makefile). */
bool __list_valid_slowpath __real___list_add_valid_or_report(struct list_head *new, struct list_head *prev,
							     struct list_head *next);
bool __list_valid_slowpath __wrap___list_add_valid_or_report(struct list_head *new, struct list_head *prev,
							     struct list_head *next);
bool __list_valid_slowpath __wrap___list_add_valid_or_report(struct list_head *new, struct list_head *prev,
							     struct list_head *next)
{
	look_around(new, prev, next, false);
	return __real___list_add_valid_or_report(new, prev, next);
}

bool __list_valid_slowpath __real___list_del_entry_valid_or_report(struct list_head *entry);
bool __list_valid_slowpath __wrap___list_del_entry_valid_or_report(struct list_head *entry);
bool __list_valid_slowpath __wrap___list_del_entry_valid_or_report(struct list_head *entry)
{
	look_around(entry, entry->prev, entry->next, true);
	return __real___list_del_entry_valid_or_report(entry);
}
