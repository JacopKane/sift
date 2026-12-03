import { size } from '$lib/format';
import type { Outcome } from '$lib/types';

/** What an emptying did, in one line. A count of 0 is left out. */
export function movedInWords({ rows }: Outcome, freed: number): string {
	const rest = counted([
		[rows.stayed, 'could not move'],
		[rows.in_part, 'moved only in part']
	]);
	if (!rows.moved && !rows.in_part) return rest || 'nothing to move';
	return rest ? `moved ${size(freed)}, ${rest}` : `moved ${size(freed)} to the Trash`;
}

/** What an undo did, in one line. A count of 0 is left out. */
export function putBackInWords(undone: Outcome): string {
	const { rows } = undone;
	const back = rows.moved ? `put ${rows.moved} back` : '';
	const rest = counted([
		[rows.in_part, rows.moved ? 'only in part' : 'went back only in part'],
		[rows.stayed, 'could not go back'],
		[rows.already_back, rows.already_back === 1 ? 'was already in place' : 'were already in place'],
		[rows.gone, rows.gone === 1 ? 'is not in the Trash' : 'are not in the Trash']
	]);
	const said = [back, rest].filter(Boolean).join(', ');
	// With a reason there may have been something to undo, so "nothing to undo" could be false.
	return said || (reasons(undone) ? 'nothing was put back' : 'nothing to undo');
}

/** Why things stayed or did not come back, one reason on each line. */
export function reasons({ refused, gone = [], about_the_record }: Outcome): string {
	return [...refused, ...gone, ...about_the_record].join('\n');
}

function counted(counts: [number, string][]): string {
	return counts
		.filter(([count]) => count)
		.map(([count, words]) => `${count} ${words}`)
		.join(', ');
}
