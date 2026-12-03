import type { Verdict } from '$lib/format';

export type PlanItem = {
	last_used: number | null;
	label: string;
	verdict: Verdict;
	size_bytes: number;
	paths: string[];
	restore: string;
	restore_time: string | null;
	rule_id: string | null;
	reason: string | null;
	excluding: string[];
};

/** Exactly what the row says, or all of what is at the path. */
export type Taking = 'row' | 'folder';

export type Plan = {
	proposals: PlanItem[];
	irreplaceable: PlanItem[];
	reclaimable_bytes: number;
	needs_review_bytes: number;
	surveyed_bytes: number;
};

export type AskResult = {
	reason: string;
	selected: { path: string; name: string; size_bytes: number }[];
	irreplaceable: string[];
	total_bytes: number;
};

export type BasketItem = {
	path: string;
	size_bytes: number;
	verdict: Verdict;
	whole: boolean;
	excluding: string[];
};

export type BasketState = {
	items: BasketItem[];
	total_bytes: number;
};

/** What an emptying or an undo did. `rows` counts what was picked, not every file in it. */
export type Outcome = {
	rows: {
		moved: number;
		in_part: number;
		stayed: number;
		gone: number;
		already_back: number;
	};
	refused: string[];
	/** Only an undo can find that something has left the Trash. */
	gone?: string[];
	about_the_record: string[];
};

export type DuplicateSet = {
	keep: string;
	copies: string[];
	size_bytes: number;
	reclaimable_bytes: number;
};

export type DuplicateReport = {
	reclaimable_bytes: number;
	files_read: number;
	sets: DuplicateSet[];
};
