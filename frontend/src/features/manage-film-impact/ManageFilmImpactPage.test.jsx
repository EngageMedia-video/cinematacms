import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { ManageFilmImpactPage } from './ManageFilmImpactPage';

const CONFIG = {
	apiUrl: '/api/v1/manage_film_impact',
	pageUrl: '/manage/film-impact',
	openUid: null,
	categories: [
		{ value: 'screening', label: 'Screened In', writable: true },
		{ value: 'featured', label: 'Featured In', writable: true },
		{ value: 'saves', label: 'Saves & Playlists', writable: false },
		{ value: 'academic', label: 'Academic Usage', writable: true },
		{ value: 'curated', label: 'Curated Into', writable: false },
	],
	statuses: [
		{ value: 'waiting_approval', label: 'Waiting for approval' },
		{ value: 'approved', label: 'Approved' },
		{ value: 'rejected', label: 'Rejected' },
	],
	limits: { titleMaxLength: 200, detailsMaxWords: 80 },
	pageSize: 50,
};

function entry(overrides = {}) {
	return {
		uid: 'b3f1c2d4-0000-4000-8000-000000000001',
		title: 'Screened at a youth climate forum in Vientiane',
		category: 'screening',
		category_label: 'Screened In',
		status: 'waiting_approval',
		status_label: 'Waiting for approval',
		details: 'Shown to about forty students.',
		media: { friendly_token: 'rivers', title: 'Rivers Remember', url: 'http://testserver/view?m=rivers' },
		user: { username: 'lintang.docs', name: 'Lintang' },
		event_date: '2026-11-20',
		add_date: '2026-11-26T08:15:00Z',
		edit_date: '2026-11-26T08:15:00Z',
		edited_by: null,
		url: 'https://example.org/forum',
		edit_url: 'http://testserver/manage/film-impact/b3f1c2d4-0000-4000-8000-000000000001/edit',
		...overrides,
	};
}

const SEMINAR = entry({
	uid: 'b3f1c2d4-0000-4000-8000-000000000002',
	title: 'Assigned in an environmental journalism seminar',
	category: 'academic',
	category_label: 'Academic Usage',
	event_date: '2026-11-10',
	url: '',
});

function page(results, counts = { waiting_approval: results.length, approved: 0, rejected: 0, all: results.length }) {
	return { count: results.length, next: null, previous: null, results, counts };
}

function json(status, body) {
	return { ok: status < 400, status, json: async () => body };
}

const SAVED_BY_MANAGER = {
	edited_by: { username: 'site_admin', name: 'Site admin' },
	edit_date: '2026-12-07T09:30:00Z',
};

// Answers the manage API the way the server does and records every request.
// `list` answers the list (called with the request URL) with a page, or [status, body];
// `detail`, `patch` and `remove` answer one entry's GET, PATCH and DELETE with [status, body].
function serve({
	list = () => page([entry(), SEMINAR]),
	detail = () => [404, { detail: 'Not found.' }],
	patch = (current, body) => [200, { ...current, ...body, ...SAVED_BY_MANAGER }],
	remove = () => [204, null],
} = {}) {
	const requests = [];
	const known = new Map([entry(), SEMINAR].map((item) => [item.uid, item]));
	const fetchMock = vi.fn(async (input, init = {}) => {
		const url = new URL(input, 'http://testserver');
		const method = (init.method || 'GET').toUpperCase();
		const body = init.body ? JSON.parse(init.body) : undefined;
		requests.push({ url, method, body });
		if (method === 'GET' && url.pathname === CONFIG.apiUrl) {
			const answer = await list(url);
			return Array.isArray(answer) ? json(...answer) : json(200, answer);
		}
		const uid = url.pathname.slice(CONFIG.apiUrl.length + 1);
		if (method === 'GET') return json(...detail(uid));
		if (method === 'PATCH') {
			const [status, answer] = await patch(known.get(uid), body);
			if (status === 200) known.set(uid, answer);
			return json(status, answer);
		}
		if (method === 'DELETE') return json(...remove(uid));
		return json(405, null);
	});
	vi.stubGlobal('fetch', fetchMock);
	return requests;
}

// A PATCH that waits until the test calls finish(), to act while a save is on its way.
function heldPatch() {
	const held = {};
	held.patch = (current, body) =>
		new Promise((resolve) => {
			held.finish = () => resolve([200, { ...current, ...body, ...SAVED_BY_MANAGER }]);
		});
	return held;
}

function rowFor(title) {
	return screen.getByRole('button', { name: title }).closest('[role="row"]');
}

function tabCounts() {
	return screen.getAllByRole('tab').map((tab) => tab.textContent);
}

function renderPage(config = {}) {
	return render(<ManageFilmImpactPage config={{ ...CONFIG, ...config }} />);
}

describe('ManageFilmImpactPage', () => {
	// "Added" and "Last edited" show in the viewer's time zone, so the tests read them in UTC.
	beforeAll(() => vi.stubEnv('TZ', 'UTC'));
	afterAll(() => vi.unstubAllEnvs());

	beforeEach(() => {
		window.history.replaceState(null, '', '/manage/film-impact');
	});

	afterEach(() => {
		vi.unstubAllGlobals();
	});

	it('lists the entries waiting for approval with a count on each status tab', async () => {
		const requests = serve({
			list: () => page([entry(), SEMINAR], { waiting_approval: 2, approved: 4, rejected: 1, all: 7 }),
		});

		renderPage();

		expect(screen.getByRole('heading', { level: 1, name: 'Film Impact' })).toBeInTheDocument();
		const table = await screen.findByRole('table', { name: 'Impact entries' });
		const rows = within(table).getAllByRole('row').slice(1);
		expect(rows).toHaveLength(2);
		expect(within(rows[0]).getByText('Screened In')).toBeInTheDocument();
		expect(
			within(rows[0]).getByRole('button', { name: 'Screened at a youth climate forum in Vientiane' })
		).toBeInTheDocument();
		expect(within(rows[0]).getByText('20 Nov 2026')).toBeInTheDocument();
		expect(within(rows[0]).getByText('Waiting for approval')).toBeInTheDocument();

		const tabs = screen.getAllByRole('tab');
		expect(tabs.map((tab) => tab.textContent)).toEqual(['Waiting for approval2', 'Approved4', 'Rejected1', 'All7']);
		expect(screen.getByRole('tab', { name: /Waiting for approval/ })).toHaveAttribute('aria-selected', 'true');
		expect(screen.getByText('Showing 2 of 2 entries')).toBeInTheDocument();

		expect(requests[0].url.searchParams.get('status')).toBe('waiting_approval');
		expect(requests[0].url.searchParams.get('sort_by')).toBe('event_date');
		expect(requests[0].url.searchParams.get('ordering')).toBe('desc');
	});

	it('asks the API for the chosen tab, filters and sort, and keeps them in the page URL', async () => {
		const user = userEvent.setup();
		const requests = serve();
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });
		const lastRequest = () => requests.at(-1).url.searchParams;

		await user.click(screen.getByRole('tab', { name: /Approved/ }));
		await waitFor(() => expect(lastRequest().get('status')).toBe('approved'));

		await user.type(screen.getByRole('searchbox', { name: 'Search' }), 'rivers');
		await waitFor(() => expect(lastRequest().get('search')).toBe('rivers'));

		await user.selectOptions(screen.getByRole('combobox', { name: 'Category' }), 'academic');
		await waitFor(() => expect(lastRequest().get('category')).toBe('academic'));

		await user.type(screen.getByLabelText('Event date from'), '2026-11-01');
		await user.type(screen.getByLabelText('Event date to'), '2026-11-30');
		await user.selectOptions(screen.getByRole('combobox', { name: 'Sort by' }), 'add_date:asc');
		await waitFor(() => expect(lastRequest().get('sort_by')).toBe('add_date'));

		expect(Object.fromEntries(lastRequest())).toEqual({
			status: 'approved',
			search: 'rivers',
			category: 'academic',
			event_date_from: '2026-11-01',
			event_date_to: '2026-11-30',
			sort_by: 'add_date',
			ordering: 'asc',
			page: '1',
		});
		expect(window.location.pathname).toBe('/manage/film-impact');
		expect(Object.fromEntries(new URLSearchParams(window.location.search))).toEqual({
			status: 'approved',
			search: 'rivers',
			category: 'academic',
			event_date_from: '2026-11-01',
			event_date_to: '2026-11-30',
			sort: 'add_date:asc',
		});
	});

	it('keeps a tab chosen while the search is still waiting to run', async () => {
		const user = userEvent.setup();
		const requests = serve();
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });

		await user.type(screen.getByRole('searchbox', { name: 'Search' }), 'rivers');
		await user.click(screen.getByRole('tab', { name: /Approved/ }));

		await waitFor(() => expect(requests.at(-1).url.searchParams.get('search')).toBe('rivers'));
		expect(requests.at(-1).url.searchParams.get('status')).toBe('approved');
		expect(new URLSearchParams(window.location.search).get('status')).toBe('approved');
	});

	it('opens the view kept in the page URL after a reload', async () => {
		window.history.replaceState(
			null,
			'',
			'/manage/film-impact?status=rejected&search=forum&category=screening&event_date_from=2026-11-01&event_date_to=2026-11-30&sort=add_date:asc&page=2'
		);
		const requests = serve();

		renderPage();

		await screen.findByRole('table', { name: 'Impact entries' });
		expect(Object.fromEntries(requests[0].url.searchParams)).toEqual({
			status: 'rejected',
			search: 'forum',
			category: 'screening',
			event_date_from: '2026-11-01',
			event_date_to: '2026-11-30',
			sort_by: 'add_date',
			ordering: 'asc',
			page: '2',
		});
		expect(screen.getByRole('tab', { name: /Rejected/ })).toHaveAttribute('aria-selected', 'true');
		expect(screen.getByRole('searchbox', { name: 'Search' })).toHaveValue('forum');
		expect(screen.getByRole('combobox', { name: 'Category' })).toHaveValue('screening');
		expect(screen.getByRole('combobox', { name: 'Sort by' })).toHaveValue('add_date:asc');
	});

	it('opens the waiting tab when the page URL names a status that does not exist', async () => {
		window.history.replaceState(null, '', '/manage/film-impact?status=archived');
		const requests = serve();

		renderPage();

		await screen.findByRole('table', { name: 'Impact entries' });
		expect(requests[0].url.searchParams.get('status')).toBe('waiting_approval');
		expect(screen.getByRole('tab', { name: /Waiting for approval/ })).toHaveAttribute('aria-selected', 'true');
	});

	it('moves between status tabs with the arrow keys', async () => {
		const user = userEvent.setup();
		const requests = serve();
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });

		screen.getByRole('tab', { name: /Waiting for approval/ }).focus();
		await user.keyboard('{ArrowLeft}');

		const allTab = screen.getByRole('tab', { name: /All/ });
		expect(allTab).toHaveFocus();
		expect(allTab).toHaveAttribute('aria-selected', 'true');
		await waitFor(() => expect(requests.at(-1).url.searchParams.has('status')).toBe(false));
	});

	it('approves an entry from its row, keeps it listed and moves it to the approved count', async () => {
		const user = userEvent.setup();
		const requests = serve({
			list: () => page([entry(), SEMINAR], { waiting_approval: 2, approved: 4, rejected: 1, all: 7 }),
		});
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });

		await user.click(
			screen.getByRole('button', { name: 'Approve Screened at a youth climate forum in Vientiane' })
		);

		const status = await screen.findByRole('status');
		expect(status).toHaveTextContent('Approved “Screened at a youth climate forum in Vientiane”');
		expect(requests.at(-1)).toMatchObject({
			method: 'PATCH',
			body: { status: 'approved' },
		});
		expect(requests.at(-1).url.pathname).toBe(`${CONFIG.apiUrl}/${entry().uid}`);
		const row = rowFor('Screened at a youth climate forum in Vientiane');
		expect(within(row).getByText('Approved')).toBeInTheDocument();
		expect(within(row).queryByRole('button', { name: /^Approve/ })).toBeNull();
		expect(tabCounts()).toEqual(['Waiting for approval1', 'Approved5', 'Rejected1', 'All7']);
	});

	it('undoes a status change made from a row', async () => {
		const user = userEvent.setup();
		const requests = serve({
			list: () => page([entry(), SEMINAR], { waiting_approval: 2, approved: 4, rejected: 1, all: 7 }),
		});
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });
		await user.click(
			screen.getByRole('button', { name: 'Reject Assigned in an environmental journalism seminar' })
		);
		await screen.findByText('Rejected “Assigned in an environmental journalism seminar”');

		await user.click(screen.getByRole('button', { name: 'Undo' }));

		await waitFor(() => expect(tabCounts()).toEqual(['Waiting for approval2', 'Approved4', 'Rejected1', 'All7']));
		expect(requests.at(-1).body).toEqual({ status: 'waiting_approval' });
		expect(
			within(rowFor('Assigned in an environmental journalism seminar')).getByText('Waiting for approval')
		).toBeInTheDocument();
		expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull();
	});

	it('drops the Undo offer once the view changes', async () => {
		const user = userEvent.setup();
		serve();
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });
		await user.click(
			screen.getByRole('button', { name: 'Approve Screened at a youth climate forum in Vientiane' })
		);
		await screen.findByRole('button', { name: 'Undo' });

		await user.click(screen.getByRole('tab', { name: /Rejected/ }));

		expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull();
	});

	it('reports a status change that fails and leaves the row as it was', async () => {
		const user = userEvent.setup();
		serve({ patch: () => [500, { detail: 'Server error' }] });
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });

		await user.click(
			screen.getByRole('button', { name: 'Approve Screened at a youth climate forum in Vientiane' })
		);

		expect(await screen.findByRole('alert')).toHaveTextContent(
			'Couldn’t approve “Screened at a youth climate forum in Vientiane”. Try again.'
		);
		expect(
			within(rowFor('Screened at a youth climate forum in Vientiane')).getByText('Waiting for approval')
		).toBeInTheDocument();
	});

	it('offers approve and reject only on entries that wait for approval', async () => {
		serve({ list: () => page([entry({ status: 'approved', status_label: 'Approved' })]) });
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });

		const row = rowFor('Screened at a youth climate forum in Vientiane');
		expect(within(row).queryByRole('button', { name: /^Approve/ })).toBeNull();
		expect(within(row).queryByRole('button', { name: /^Reject/ })).toBeNull();
		expect(within(row).getByRole('button', { name: 'Review' })).toBeInTheDocument();
	});

	it('shows page 1 with previous and next turned off when every entry fits on one page', async () => {
		serve();
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });

		const pages = screen.getByRole('navigation', { name: 'Pages' });
		expect(
			within(pages)
				.getAllByRole('button')
				.map((button) => button.textContent)
		).toEqual(['‹', '1', '›']);
		expect(within(pages).getByRole('button', { name: 'Page 1' })).toHaveAttribute('aria-current', 'page');
		expect(within(pages).getByRole('button', { name: 'Previous page' })).toBeDisabled();
		expect(within(pages).getByRole('button', { name: 'Next page' })).toBeDisabled();
	});

	it('moves to the next page of entries and keeps the page in the URL', async () => {
		const user = userEvent.setup();
		const requests = serve({ list: () => ({ ...page([entry(), SEMINAR]), count: 120 }) });
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });
		const pages = screen.getByRole('navigation', { name: 'Pages' });
		expect(
			within(pages)
				.getAllByRole('button', { name: /^Page / })
				.map((button) => button.textContent)
		).toEqual(['1', '2', '3']);

		await user.click(within(pages).getByRole('button', { name: 'Next page' }));

		await waitFor(() => expect(requests.at(-1).url.searchParams.get('page')).toBe('2'));
		expect(new URLSearchParams(window.location.search).get('page')).toBe('2');
		expect(screen.getByRole('button', { name: 'Page 2' })).toHaveAttribute('aria-current', 'page');
	});

	it('goes back to page 1 when the page in the URL no longer exists', async () => {
		window.history.replaceState(null, '', '/manage/film-impact?page=3');
		const requests = serve({
			list: (url) =>
				url.searchParams.get('page') === '3' ? [404, { detail: 'Invalid page.' }] : page([entry()]),
		});

		renderPage();

		await screen.findByRole('table', { name: 'Impact entries' });
		expect(requests.at(-1).url.searchParams.get('page')).toBe('1');
		expect(new URLSearchParams(window.location.search).has('page')).toBe(false);
		expect(screen.getByRole('button', { name: 'Page 1' })).toHaveAttribute('aria-current', 'page');
	});

	describe('review drawer', () => {
		async function openReview(user, title = 'Screened at a youth climate forum in Vientiane') {
			await screen.findByRole('table', { name: 'Impact entries' });
			await user.click(within(rowFor(title)).getByRole('button', { name: 'Review' }));
			return screen.findByRole('dialog', { name: 'Review entry' });
		}

		it('shows the entry with its film, submitter, dates and fields', async () => {
			const user = userEvent.setup();
			serve();
			renderPage();

			const drawer = await openReview(user);

			expect(within(drawer).getByRole('heading', { name: 'Screened In' })).toBeInTheDocument();
			expect(within(drawer).getByText('Waiting for approval')).toBeInTheDocument();
			expect(within(drawer).getByRole('link', { name: 'Rivers Remember' })).toHaveAttribute(
				'href',
				'http://testserver/view?m=rivers'
			);
			expect(within(drawer).getByText('lintang.docs')).toBeInTheDocument();
			expect(within(drawer).getByText('26 Nov 2026')).toBeInTheDocument();
			expect(within(drawer).getByText('Not edited yet')).toBeInTheDocument();
			expect(within(drawer).getByRole('combobox', { name: 'Category' })).toHaveValue('screening');
			expect(within(drawer).getByRole('textbox', { name: /^Title/ })).toHaveValue(
				'Screened at a youth climate forum in Vientiane'
			);
			expect(within(drawer).getByText('46 / 200')).toBeInTheDocument();
			expect(within(drawer).getByLabelText(/^Event date/)).toHaveValue('2026-11-20');
			expect(within(drawer).getByRole('textbox', { name: 'Link' })).toHaveValue('https://example.org/forum');
			expect(within(drawer).getByRole('link', { name: 'Open link in a new tab' })).toHaveAttribute(
				'href',
				'https://example.org/forum'
			);
			expect(within(drawer).getByRole('textbox', { name: 'Details' })).toHaveValue(
				'Shown to about forty students.'
			);
			expect(within(drawer).getByText('5 / 80 words')).toBeInTheDocument();
			expect(within(drawer).getByRole('button', { name: 'Save' })).toBeDisabled();
		});

		it('names the last manager who edited the entry', async () => {
			const user = userEvent.setup();
			serve({ list: () => page([entry(SAVED_BY_MANAGER)]) });
			renderPage();

			const drawer = await openReview(user);

			expect(within(drawer).getByText('site_admin · 7 Dec 2026')).toBeInTheDocument();
		});

		it('moves focus into the drawer, closes on Escape and returns focus to the row', async () => {
			const user = userEvent.setup();
			serve();
			renderPage();

			const drawer = await openReview(user);
			expect(drawer).toContainElement(document.activeElement);

			await user.keyboard('{Escape}');

			await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
			expect(
				within(rowFor('Screened at a youth climate forum in Vientiane')).getByRole('button', { name: 'Review' })
			).toHaveFocus();
		});

		it('keeps a category the site counts by itself locked', async () => {
			const user = userEvent.setup();
			serve({
				list: () =>
					page([
						entry({
							category: 'curated',
							category_label: 'Curated Into',
							title: 'Curated into Water and Memory',
						}),
					]),
			});
			renderPage();

			const drawer = await openReview(user, 'Curated into Water and Memory');

			const category = within(drawer).getByRole('textbox', { name: 'Category' });
			expect(category).toBeDisabled();
			expect(category).toHaveValue('Curated Into');
			expect(
				within(drawer).getByText('The site counts this category on its own, so it can’t be changed here.')
			).toBeInTheDocument();
		});

		it('lets a manager choose only the categories a viewer can submit', async () => {
			const user = userEvent.setup();
			serve();
			renderPage();

			const drawer = await openReview(user);

			const options = within(within(drawer).getByRole('combobox', { name: 'Category' })).getAllByRole('option');
			expect(options.map((option) => option.textContent)).toEqual([
				'Screened In',
				'Featured In',
				'Academic Usage',
			]);
		});

		it('opens from the entry title too', async () => {
			const user = userEvent.setup();
			serve();
			renderPage();
			await screen.findByRole('table', { name: 'Impact entries' });

			await user.click(screen.getByRole('button', { name: 'Assigned in an environmental journalism seminar' }));

			const drawer = await screen.findByRole('dialog', { name: 'Review entry' });
			expect(within(drawer).getByRole('heading', { name: 'Academic Usage' })).toBeInTheDocument();
		});

		it('saves only the fields that changed and shows who saved them', async () => {
			const user = userEvent.setup();
			const requests = serve();
			renderPage();
			const drawer = await openReview(user);
			const title = within(drawer).getByRole('textbox', { name: /^Title/ });

			await user.clear(title);
			await user.type(title, 'Open-air screening at the harbour');
			await user.click(within(drawer).getByRole('button', { name: 'Save' }));

			expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
			expect(requests.at(-1)).toMatchObject({
				method: 'PATCH',
				body: { title: 'Open-air screening at the harbour' },
			});
			expect(within(drawer).getByText('site_admin · 7 Dec 2026')).toBeInTheDocument();
			expect(within(drawer).getByRole('button', { name: 'Save' })).toBeDisabled();
			expect(
				screen.getByRole('button', { name: 'Open-air screening at the harbour', hidden: true })
			).toBeInTheDocument();
		});

		it('reloads the list when an edit can move the entry out of the active filters', async () => {
			const user = userEvent.setup();
			window.history.replaceState(null, '', '/manage/film-impact?category=screening');
			const academic = {
				...entry(),
				category: 'academic',
				category_label: 'Academic Usage',
				...SAVED_BY_MANAGER,
			};
			let edited = false;
			const requests = serve({
				list: () =>
					edited
						? page([], { waiting_approval: 0, approved: 2, rejected: 0, all: 2 })
						: page([entry()], { waiting_approval: 1, approved: 2, rejected: 0, all: 3 }),
				detail: () => [200, academic],
				patch: () => {
					edited = true;
					return [200, academic];
				},
			});
			renderPage();
			const drawer = await openReview(user);

			await user.selectOptions(within(drawer).getByRole('combobox', { name: 'Category' }), 'academic');
			await user.click(within(drawer).getByRole('button', { name: 'Save' }));

			expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
			await waitFor(() =>
				expect(screen.getAllByRole('tab', { hidden: true }).map((tab) => tab.textContent)).toEqual([
					'Waiting for approval0',
					'Approved2',
					'Rejected0',
					'All2',
				])
			);
			expect(requests.at(-1).method).toBe('GET');
			expect(screen.getByRole('dialog', { name: 'Review entry' })).toBeInTheDocument();
		});

		it('shows a server error next to its field', async () => {
			const user = userEvent.setup();
			serve({ patch: () => [400, { url: ['Link is not trustworthy. Please use a secure HTTPS link.'] }] });
			renderPage();
			const drawer = await openReview(user);
			const link = within(drawer).getByRole('textbox', { name: 'Link' });

			await user.clear(link);
			await user.type(link, 'http://example.org/forum');
			await user.click(within(drawer).getByRole('button', { name: 'Save' }));

			const error = await within(drawer).findByText('Link is not trustworthy. Please use a secure HTTPS link.');
			expect(link).toHaveAttribute('aria-invalid', 'true');
			expect(link).toHaveAttribute('aria-describedby', error.id);
		});

		it('keeps Save and Approve off while the title is empty or the details run over the word limit', async () => {
			const user = userEvent.setup();
			serve();
			renderPage();
			const drawer = await openReview(user);
			const save = within(drawer).getByRole('button', { name: 'Save' });
			const approve = within(drawer).getByRole('button', { name: 'Approve' });

			await user.clear(within(drawer).getByRole('textbox', { name: /^Title/ }));
			expect(within(drawer).getByText('0 / 200')).toBeInTheDocument();
			expect(save).toBeDisabled();
			expect(approve).toBeDisabled();

			await user.type(within(drawer).getByRole('textbox', { name: /^Title/ }), 'Harbour screening');
			const details = within(drawer).getByRole('textbox', { name: 'Details' });
			await user.clear(details);
			await user.click(details);
			await user.paste(Array.from({ length: 81 }, (_, index) => `word${index}`).join(' '));
			expect(within(drawer).getByText('81 / 80 words')).toBeInTheDocument();
			expect(save).toBeDisabled();
			expect(approve).toBeDisabled();
		});

		it('approves from the drawer and saves the edits with it', async () => {
			const user = userEvent.setup();
			const requests = serve({
				list: () => page([entry(), SEMINAR], { waiting_approval: 2, approved: 4, rejected: 1, all: 7 }),
			});
			renderPage();
			const drawer = await openReview(user);
			await user.type(within(drawer).getByRole('textbox', { name: 'Details' }), ' Then a discussion.');

			await user.click(within(drawer).getByRole('button', { name: 'Approve' }));

			expect(await within(drawer).findByText('Approved. It now shows on the film page.')).toBeInTheDocument();
			expect(requests.at(-1).body).toEqual({
				details: 'Shown to about forty students. Then a discussion.',
				status: 'approved',
			});
			expect(within(drawer).getByText('Approved')).toBeInTheDocument();
			expect(within(drawer).getByRole('button', { name: 'Approve' })).toBeDisabled();
			expect(screen.getAllByRole('tab', { hidden: true }).map((tab) => tab.textContent)).toEqual([
				'Waiting for approval1',
				'Approved5',
				'Rejected1',
				'All7',
			]);
		});

		it('drops the Undo offer once the same entry is saved from its drawer', async () => {
			const user = userEvent.setup();
			serve();
			renderPage();
			await screen.findByRole('table', { name: 'Impact entries' });
			await user.click(
				screen.getByRole('button', { name: 'Approve Screened at a youth climate forum in Vientiane' })
			);
			await screen.findByRole('button', { name: 'Undo' });
			const drawer = await openReview(user);

			await user.click(within(drawer).getByRole('button', { name: 'Reject' }));

			expect(
				await within(drawer).findByText('Rejected. The submitter’s entry stays hidden.')
			).toBeInTheDocument();
			expect(screen.queryByRole('button', { name: 'Undo', hidden: true })).toBeNull();
		});

		it('rejects from the drawer', async () => {
			const user = userEvent.setup();
			const requests = serve();
			renderPage();
			const drawer = await openReview(user);

			await user.click(within(drawer).getByRole('button', { name: 'Reject' }));

			expect(
				await within(drawer).findByText('Rejected. The submitter’s entry stays hidden.')
			).toBeInTheDocument();
			expect(requests.at(-1).body).toEqual({ status: 'rejected' });
			expect(within(drawer).getByRole('button', { name: 'Reject' })).toBeDisabled();
		});

		it('deletes an entry after asking, then reloads the page so it refills and the counts match', async () => {
			const user = userEvent.setup();
			const harbour = entry({
				uid: 'b3f1c2d4-0000-4000-8000-000000000003',
				title: 'Open-air screening at a fishing cooperative',
				event_date: '2026-11-24',
			});
			let deleted = false;
			const requests = serve({
				list: () =>
					deleted
						? {
								...page([SEMINAR, harbour], { waiting_approval: 2, approved: 4, rejected: 1, all: 7 }),
								count: 2,
							}
						: {
								...page([entry(), SEMINAR], { waiting_approval: 3, approved: 4, rejected: 1, all: 8 }),
								count: 3,
							},
				remove: () => {
					deleted = true;
					return [204, null];
				},
			});
			renderPage({ pageSize: 2 });
			const drawer = await openReview(user);

			await user.click(within(drawer).getByRole('button', { name: 'Delete' }));
			const confirm = within(drawer).getByRole('alertdialog', { name: 'Confirm delete' });
			expect(confirm).toHaveTextContent('Delete this entry? It disappears from the film page too.');
			expect(within(confirm).getByRole('button', { name: 'Cancel' })).toHaveFocus();
			await user.click(within(confirm).getByRole('button', { name: 'Cancel' }));
			expect(within(drawer).queryByRole('alertdialog')).toBeNull();
			expect(within(drawer).getByRole('button', { name: 'Delete' })).toHaveFocus();
			expect(requests.some((request) => request.method === 'DELETE')).toBe(false);

			await user.click(within(drawer).getByRole('button', { name: 'Delete' }));
			await user.click(within(drawer).getByRole('button', { name: 'Delete entry' }));

			await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
			const removal = requests.find((request) => request.method === 'DELETE');
			expect(removal.url.pathname).toBe(`${CONFIG.apiUrl}/${entry().uid}`);
			expect(screen.queryByRole('button', { name: 'Screened at a youth climate forum in Vientiane' })).toBeNull();
			expect(screen.getByRole('status')).toHaveTextContent(
				'Deleted “Screened at a youth climate forum in Vientiane”'
			);
			expect(
				await screen.findByRole('button', { name: 'Open-air screening at a fishing cooperative' })
			).toBeInTheDocument();
			expect(tabCounts()).toEqual(['Waiting for approval2', 'Approved4', 'Rejected1', 'All7']);
			expect(screen.getByText('Showing 2 of 2 entries')).toBeInTheDocument();
		});

		it('keeps a status change when a list reload that started before it answers after it', async () => {
			const user = userEvent.setup();
			let lists = 0;
			let answerReload;
			serve({
				list: () => {
					lists += 1;
					if (lists === 1)
						return page([entry(), SEMINAR], { waiting_approval: 2, approved: 4, rejected: 1, all: 7 });
					// The reload after the delete reads the server before the approval below.
					return new Promise((resolve) => {
						answerReload = () =>
							resolve(page([SEMINAR], { waiting_approval: 1, approved: 4, rejected: 1, all: 6 }));
					});
				},
			});
			renderPage();
			const drawer = await openReview(user);
			await user.click(within(drawer).getByRole('button', { name: 'Delete' }));
			await user.click(within(drawer).getByRole('button', { name: 'Delete entry' }));
			await waitFor(() => expect(answerReload).toBeTypeOf('function'));

			await user.click(
				screen.getByRole('button', { name: 'Approve Assigned in an environmental journalism seminar' })
			);
			await screen.findByText('Approved “Assigned in an environmental journalism seminar”');
			answerReload();
			// Give the old answer time to arrive; it must not bring the row back to waiting.
			await new Promise((resolve) => setTimeout(resolve, 50));

			expect(
				within(rowFor('Assigned in an environmental journalism seminar')).getByText('Approved')
			).toBeInTheDocument();
			expect(tabCounts()).toEqual(['Waiting for approval0', 'Approved5', 'Rejected1', 'All6']);
		});

		it('brings the counts up to date after deleting an entry that an old edit link opened', async () => {
			const user = userEvent.setup();
			window.history.replaceState(null, '', `/manage/film-impact/${SEMINAR.uid}/edit`);
			let deleted = false;
			serve({
				list: () =>
					page(
						[entry()],
						deleted
							? { waiting_approval: 1, approved: 4, rejected: 1, all: 6 }
							: { waiting_approval: 2, approved: 4, rejected: 1, all: 7 }
					),
				detail: (uid) => (uid === SEMINAR.uid ? [200, SEMINAR] : [404, { detail: 'Not found.' }]),
				remove: () => {
					deleted = true;
					return [204, null];
				},
			});
			renderPage({ openUid: SEMINAR.uid });
			const drawer = await screen.findByRole('dialog', { name: 'Review entry' });

			await user.click(within(drawer).getByRole('button', { name: 'Delete' }));
			await user.click(within(drawer).getByRole('button', { name: 'Delete entry' }));

			await waitFor(() =>
				expect(tabCounts()).toEqual(['Waiting for approval1', 'Approved4', 'Rejected1', 'All6'])
			);
		});

		it('keeps the drawer open when a delete fails', async () => {
			const user = userEvent.setup();
			serve({ remove: () => [500, null] });
			renderPage();
			const drawer = await openReview(user);

			await user.click(within(drawer).getByRole('button', { name: 'Delete' }));
			await user.click(within(drawer).getByRole('button', { name: 'Delete entry' }));

			expect(await within(drawer).findByText('The entry wasn’t deleted. Try again.')).toBeInTheDocument();
			expect(screen.getByRole('dialog', { name: 'Review entry' })).toBeInTheDocument();
		});

		it('asks before closing with unsaved changes', async () => {
			const user = userEvent.setup();
			const requests = serve();
			renderPage();
			const drawer = await openReview(user);
			await user.type(within(drawer).getByRole('textbox', { name: /^Title/ }), ' and a river walk');

			await user.keyboard('{Escape}');
			const confirm = within(drawer).getByRole('alertdialog', { name: 'Discard changes' });
			expect(within(confirm).getByRole('button', { name: 'Keep editing' })).toHaveFocus();
			await user.click(within(confirm).getByRole('button', { name: 'Keep editing' }));
			expect(within(drawer).getByRole('textbox', { name: /^Title/ })).toHaveValue(
				'Screened at a youth climate forum in Vientiane and a river walk'
			);

			await user.click(within(drawer).getByRole('button', { name: 'Close review panel' }));
			await user.click(within(drawer).getByRole('button', { name: 'Discard changes' }));

			await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
			expect(
				screen.getByRole('button', { name: 'Screened at a youth climate forum in Vientiane' })
			).toBeInTheDocument();
			expect(requests.some((request) => request.method === 'PATCH')).toBe(false);
		});

		it('stays open, and keeps its question, while a save is on its way', async () => {
			const user = userEvent.setup();
			const held = heldPatch();
			serve({ patch: held.patch });
			renderPage();
			const drawer = await openReview(user);
			await user.type(within(drawer).getByRole('textbox', { name: /^Title/ }), ' and a river walk');
			await user.keyboard('{Escape}');

			await user.click(within(drawer).getByRole('button', { name: 'Save' }));
			expect(within(drawer).getByRole('button', { name: 'Discard changes' })).toBeDisabled();
			await user.keyboard('{Escape}');

			expect(screen.getByRole('dialog', { name: 'Review entry' })).toBeInTheDocument();
			expect(within(drawer).getByRole('alertdialog', { name: 'Discard changes' })).toBeInTheDocument();
			held.finish();
			expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
		});

		it('keeps an edit typed while a save is on its way', async () => {
			const user = userEvent.setup();
			const held = heldPatch();
			serve({ patch: held.patch });
			renderPage();
			const drawer = await openReview(user);
			const title = within(drawer).getByRole('textbox', { name: /^Title/ });
			const details = within(drawer).getByRole('textbox', { name: 'Details' });
			await user.type(title, ' and a river walk');
			await user.click(within(drawer).getByRole('button', { name: 'Save' }));

			await user.type(details, ' Then tea.');
			held.finish();

			expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
			expect(title).toHaveValue('Screened at a youth climate forum in Vientiane and a river walk');
			expect(details).toHaveValue('Shown to about forty students. Then tea.');
			expect(within(drawer).getByRole('button', { name: 'Save' })).toBeEnabled();
		});

		it('opens the entry of an old edit link over the list, and closing returns to the list URL', async () => {
			const user = userEvent.setup();
			window.history.replaceState(null, '', `/manage/film-impact/${SEMINAR.uid}/edit`);
			const requests = serve({
				list: () => page([entry()]),
				detail: (uid) => (uid === SEMINAR.uid ? [200, SEMINAR] : [404, { detail: 'Not found.' }]),
			});

			renderPage({ openUid: SEMINAR.uid });

			const drawer = await screen.findByRole('dialog', { name: 'Review entry' });
			expect(within(drawer).getByRole('textbox', { name: /^Title/ })).toHaveValue(
				'Assigned in an environmental journalism seminar'
			);
			expect(requests.some((request) => request.url.pathname === `${CONFIG.apiUrl}/${SEMINAR.uid}`)).toBe(true);

			await user.click(within(drawer).getByRole('button', { name: 'Close review panel' }));

			await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
			expect(window.location.pathname).toBe('/manage/film-impact');
		});

		it('says so when an old edit link names an entry that no longer exists', async () => {
			const user = userEvent.setup();
			window.history.replaceState(null, '', '/manage/film-impact/b3f1c2d4-0000-4000-8000-00000000dead/edit');
			serve();

			renderPage({ openUid: 'b3f1c2d4-0000-4000-8000-00000000dead' });

			expect(await screen.findByRole('alert')).toHaveTextContent('That entry no longer exists.');
			expect(screen.queryByRole('dialog')).toBeNull();
			await user.click(screen.getByRole('button', { name: 'Dismiss' }));
			expect(window.location.pathname).toBe('/manage/film-impact');
		});

		it('offers to try again when an old edit link fails to load for another reason', async () => {
			const user = userEvent.setup();
			window.history.replaceState(null, '', `/manage/film-impact/${SEMINAR.uid}/edit`);
			let attempts = 0;
			serve({
				list: () => page([entry()]),
				detail: () => {
					attempts += 1;
					return attempts === 1 ? [500, { detail: 'Server error' }] : [200, SEMINAR];
				},
			});

			renderPage({ openUid: SEMINAR.uid });

			expect(await screen.findByRole('alert')).toHaveTextContent('That entry didn’t load.');
			expect(screen.queryByText('That entry no longer exists.')).toBeNull();
			await user.click(screen.getByRole('button', { name: 'Try again' }));

			const drawer = await screen.findByRole('dialog', { name: 'Review entry' });
			expect(within(drawer).getByRole('textbox', { name: /^Title/ })).toHaveValue(
				'Assigned in an environmental journalism seminar'
			);
		});

		it('copies the link', async () => {
			const user = userEvent.setup();
			serve();
			renderPage();
			const drawer = await openReview(user);
			const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();

			await user.click(within(drawer).getByRole('button', { name: 'Copy link' }));

			expect(writeText).toHaveBeenCalledWith('https://example.org/forum');
			expect(await within(drawer).findByText('Link copied')).toBeInTheDocument();
		});
	});
});
