// The page URL keeps the view, so a reload or a shared link opens the same tab, filters, sort and page.
export const DEFAULT_FILTERS = {
	status: 'waiting_approval',
	search: '',
	category: '',
	from: '',
	to: '',
	sort: 'event_date:desc',
	page: 1,
};

export const SORT_OPTIONS = [
	{ value: 'event_date:desc', label: 'Event date, newest' },
	{ value: 'event_date:asc', label: 'Event date, oldest' },
	{ value: 'add_date:desc', label: 'Date added, newest' },
	{ value: 'add_date:asc', label: 'Date added, oldest' },
];

const URL_KEYS = { search: 'search', category: 'category', from: 'event_date_from', to: 'event_date_to' };

export function readFilters(search) {
	const params = new URLSearchParams(search);
	const page = Number.parseInt(params.get('page'), 10);
	const sort = params.get('sort');
	return {
		...DEFAULT_FILTERS,
		status: params.get('status') || DEFAULT_FILTERS.status,
		...Object.fromEntries(Object.entries(URL_KEYS).map(([key, name]) => [key, params.get(name) || ''])),
		sort: SORT_OPTIONS.some((option) => option.value === sort) ? sort : DEFAULT_FILTERS.sort,
		page: page > 0 ? page : 1,
	};
}

export function filtersToSearch(filters) {
	const params = new URLSearchParams();
	if (filters.status !== DEFAULT_FILTERS.status) params.set('status', filters.status);
	Object.entries(URL_KEYS).forEach(([key, name]) => {
		if (filters[key]) params.set(name, filters[key]);
	});
	if (filters.sort !== DEFAULT_FILTERS.sort) params.set('sort', filters.sort);
	if (filters.page > 1) params.set('page', String(filters.page));
	const query = params.toString();
	return query ? `?${query}` : '';
}

export function filtersToApiParams(filters) {
	const [sortBy, ordering] = filters.sort.split(':');
	const params = new URLSearchParams();
	if (filters.status !== 'all') params.set('status', filters.status);
	Object.entries(URL_KEYS).forEach(([key, name]) => {
		if (filters[key]) params.set(name, filters[key]);
	});
	params.set('sort_by', sortBy);
	params.set('ordering', ordering);
	params.set('page', String(filters.page));
	return params;
}
