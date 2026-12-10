const DATE_ONLY = /^\d{4}-\d{2}-\d{2}$/;

/** "20 Nov 2026". A date without a time is read in UTC, so it never shifts a day. */
export function formatDate(value) {
	if (!value) return '—';
	const date = new Date(value);
	if (Number.isNaN(date.getTime())) return '—';
	return date.toLocaleDateString('en-GB', {
		day: 'numeric',
		month: 'short',
		year: 'numeric',
		timeZone: DATE_ONLY.test(value) ? 'UTC' : undefined,
	});
}
