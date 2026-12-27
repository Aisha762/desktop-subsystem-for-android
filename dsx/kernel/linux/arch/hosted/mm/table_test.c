// SPDX-License-Identifier: GPL-2.0-only OR Apache-2.0
/*
 * nfr1_a_page_table_that_became_empty_goes_back_while_its_process_runs
 *
 * An address space has two page tables' worth of pages, and lets go of what is in one of them, as an
 * allocator of a program does with memory it does not need now. That table is freed at once, the
 * other stays and its pages hold what they did, and the pages of the first can be used again. The
 * freed table's memory goes to the host with the other small free blocks (small.c).
 *
 * nfr1_page_tables_of_files_alone_go_when_nobody_looks
 *
 * Two runs of 2 MiB have pages of a file, each mapped in two parts as libraries lie side by side. The
 * program changed a page in the second. When nobody looks at the guest, the table of the first goes and
 * the other stays with the change in it. All pages read what they did after that.
 */

#include <linux/file.h>
#include <linux/init.h>
#include <linux/kthread.h>
#include <linux/mm.h>
#include <linux/mman.h>
#include <linux/page-flags.h>
#include <linux/pgtable.h>
#include <linux/rcupdate.h>
#include <linux/sched/mm.h>
#include <linux/shmem_fs.h>
#include <linux/uaccess.h>

#include <asm/report.h>

#include "../../../mm/internal.h"

#define AT	(1UL << 32)

/* The table of `at`, or NULL. Nobody else has the address space. */
static struct page *__init table_at(struct mm_struct *mm, unsigned long at)
{
	pud_t *pud = pud_offset(p4d_offset(pgd_offset(mm, at), at), at);
	pmd_t pmd = pud_none(*pud) ? __pmd(0) : pmdp_get(pmd_offset(pud, at));

	return pmd_none(pmd) || pmd_leaf(pmd) ? NULL : pmd_page(pmd);
}

/* Whether the page is in a free block that the host has back. */
static bool __init host_has(struct page *page)
{
	unsigned long pfn = page_to_pfn(page);
	unsigned int order;

	for (order = 0; order < NR_PAGE_ORDERS; order++) {
		struct page *block = pfn_to_page(ALIGN_DOWN(pfn, 1UL << order));

		if (PageBuddy(block) && buddy_order(block) >= order)
			return PageReported(block);
	}
	return false;
}

static const char *__init tables(struct mm_struct *mm)
{
	struct page *first, *second;
	unsigned long at, before, word;

	if (vm_mmap(NULL, AT, 2 * PMD_SIZE, PROT_READ | PROT_WRITE,
		    MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, 0) != AT)
		return "no memory was mapped";
	/* Small pages, so that there are tables. */
	if (IS_ENABLED(CONFIG_TRANSPARENT_HUGEPAGE) &&
	    do_madvise(mm, AT, 2 * PMD_SIZE, MADV_NOHUGEPAGE))
		return "huge pages could not be turned off";
	for (at = AT; at < AT + 2 * PMD_SIZE; at += PAGE_SIZE)
		if (put_user(at, (unsigned long __user *)at))
			return "a page could not be written";
	first = table_at(mm, AT);
	second = table_at(mm, AT + PMD_SIZE);
	before = mm_pgtables_bytes(mm);
	if (!first || !second || first == second)
		return "there are not two tables";
	if (do_madvise(mm, AT, PMD_SIZE, MADV_DONTNEED))
		return "the pages were not let go of";
	if (table_at(mm, AT) || mm_pgtables_bytes(mm) != before - PAGE_SIZE)
		return "the empty table is there still";
	if (table_at(mm, AT + PMD_SIZE) != second)
		return "the other table went";
	/* Whoever still read it is done, and then it is free. */
	rcu_barrier();
	hosted_small_test();
	if (!host_has(first))
		return "the host does not have the table's memory back";
	for (at = AT + PMD_SIZE; at < AT + 2 * PMD_SIZE; at += PAGE_SIZE)
		if (get_user(word, (unsigned long __user *)at) || word != at)
			return "a page of the other table lost what it held";
	if (get_user(word, (unsigned long __user *)AT) || word)
		return "a page that was let go of does not read as zeros";
	if (put_user(AT, (unsigned long __user *)AT) ||
	    get_user(word, (unsigned long __user *)AT) || word != AT)
		return "a page that was let go of cannot be used again";
	return NULL;
}

/* What the file holds at byte `at`. */
static unsigned long __init held(unsigned long at)
{
	return at + 1;
}

/* Whether each page of the two runs reads as the file, but for the one that was changed. */
static bool __init reads(unsigned long changed)
{
	unsigned long at, word;

	for (at = 0; at < 2 * PMD_SIZE; at += PAGE_SIZE)
		if (get_user(word, (unsigned long __user *)(AT + at)) ||
		    word != (at == changed ? ~0UL : held(at)))
			return false;
	return true;
}

static const char *__init of_files(struct mm_struct *mm, struct file *file)
{
	const unsigned long part = PMD_SIZE / 2, changed = PMD_SIZE + part;
	struct page *second;
	unsigned long at, before;
	loff_t to;

	for (at = 0; at < 2 * PMD_SIZE; at += PAGE_SIZE) {
		unsigned long word = held(at);

		to = at;
		if (kernel_write(file, &word, sizeof(word), &to) != sizeof(word))
			return "the file could not be written";
	}
	/* What may be done with them differs, so that they stay apart. */
	for (at = 0; at < 2 * PMD_SIZE; at += part)
		if (vm_mmap(file, AT + at, part,
			    at % PMD_SIZE ? PROT_READ | PROT_WRITE : PROT_READ,
			    MAP_PRIVATE | MAP_FIXED, at) != AT + at)
			return "the file was not mapped";
	if (put_user(~0UL, (unsigned long __user *)(AT + changed)) || !reads(changed))
		return "the file does not read as it was written";
	second = table_at(mm, AT + PMD_SIZE);
	before = mm_pgtables_bytes(mm);
	if (!table_at(mm, AT) || !second)
		return "the file's pages are in no tables";
	if (hosted_tables_of(mm) != 1)
		return "not one table of files alone went";
	if (table_at(mm, AT) || mm_pgtables_bytes(mm) != before - PAGE_SIZE)
		return "the table of files alone is there still";
	if (table_at(mm, AT + PMD_SIZE) != second)
		return "the table with a change of the program's went";
	if (!reads(changed))
		return "a page reads otherwise after its table went";
	return NULL;
}

/* In an address space of its own. */
static const char *__init tables_of_files(void)
{
	struct file *file = shmem_kernel_file_setup("hosted_table", 2 * PMD_SIZE, 0);
	struct mm_struct *mm = mm_alloc();
	const char *wrong = "no address space or no file";

	if (mm && !IS_ERR(file)) {
		kthread_use_mm(mm);
		wrong = of_files(mm, file);
		kthread_unuse_mm(mm);
	}
	if (mm)
		mmput(mm);
	if (!IS_ERR(file))
		fput(file);
	return wrong;
}

static int __init table_test(void)
{
	struct mm_struct *mm = mm_alloc();
	const char *wrong = "no address space";

	if (mm) {
		kthread_use_mm(mm);
		wrong = tables(mm);
		kthread_unuse_mm(mm);
		mmput(mm);
	}
	if (!wrong)
		wrong = tables_of_files();
	pr_info("hosted_table: %s: %s\n", wrong ? "FAILED" : "PASSED",
		wrong ?: "an empty page table went back while its process ran, and one of files alone at rest");
	return 0;
}
late_initcall_sync(table_test);
