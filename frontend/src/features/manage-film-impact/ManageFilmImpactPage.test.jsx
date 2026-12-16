import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { ManageFilmImpactPage } from './ManageFilmImpactPage';

const CONFIG = {
	apiUrl: '/api/v1/manage_film_impact',
	pageUrl: '/manage/film-impact',
	openUid: null,
	categories: [
		{ value: 'screening', label: 'Screened In' },
		{ value: 'article', label: 'Article or Review' },
		{ value: 'referenced', label: 'Referenced in Another Work' },
		{ value: 'award', label: 'Award' },
		{ value: 'teaching', label: 'Teaching or Research' },
		{ value: 'featured', label: 'Featured In' },
		{ value: 'saves', label: 'Saves & Playlists' },
		{ value: 'academic', label: 'Academic Usage' },
		{ value: 'curated', label: 'Curated Into' },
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
		year: 2026,
		is_online: false,
		city: 'Vientiane',
		country: 'LA',
		organiser: 'Mekong Youth Network',
		organiser_private: false,
		creator: '',
		term: '',
		publication: '',
		medium: '',
		award_result: '',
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
	year: null,
	city: '',
	country: '',
	organiser: '',
	url: '',
});

const SEMINAR_APPROVED = { ...SEMINAR, status: 'approved', status_label: 'Approved' };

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
// `detail`, `patch` and `remove` answer one entry's GET, PATCH and DELETE with [status, body],
// or a promise of it.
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
		if (method === 'GET') return json(...(await detail(uid)));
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

// Approves or rejects from a row, then answers yes in the dialog that asks first.
async function setStatusFromRow(user, action, title) {
	await user.click(screen.getByRole('button', { name: `${action} ${title}` }));
	const question = screen.getByRole('dialog', { name: `${action} this entry?` });
	await user.click(within(question).getByRole('button', { name: action.toUpperCase() }));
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

	it('shows the film, linked to its page, and the submitter under each entry title', async () => {
		const DELTA = {
			...SEMINAR,
			media: { friendly_token: 'delta', title: 'Voices from the Delta', url: 'http://testserver/view?m=delta' },
			user: { username: 'mai.n', name: 'Mai' },
		};
		serve({ list: () => page([entry(), DELTA]) });
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });

		expect(screen.getByRole('columnheader', { name: 'Entry' })).toBeInTheDocument();
		const forum = rowFor('Screened at a youth climate forum in Vientiane');
		expect(within(forum).getByRole('link', { name: 'Rivers Remember' })).toHaveAttribute(
			'href',
			'http://testserver/view?m=rivers'
		);
		expect(within(forum).getByText(/lintang\.docs/)).toBeInTheDocument();
		const seminar = rowFor('Assigned in an environmental journalism seminar');
		expect(within(seminar).getByRole('link', { name: 'Voices from the Delta' })).toHaveAttribute(
			'href',
			'http://testserver/view?m=delta'
		);
		expect(within(seminar).getByText(/mai\.n/)).toBeInTheDocument();
	});

	it('names a film with no title as an untitled video, in the row and in the drawer', async () => {
		const user = userEvent.setup();
		const untitled = {
			...SEMINAR,
			media: { friendly_token: 'notitle', title: '', url: 'http://testserver/view?m=notitle' },
		};
		serve({ list: () => page([untitled]), detail: () => [200, untitled] });
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });

		const row = rowFor(SEMINAR.title);
		expect(within(row).getByRole('link', { name: 'Untitled video' })).toHaveAttribute(
			'href',
			'http://testserver/view?m=notitle'
		);
		await user.click(within(row).getByRole('button', { name: 'REVIEW' }));
		const drawer = await screen.findByRole('dialog', { name: 'Review entry' });
		expect(within(drawer).getByRole('link', { name: 'Untitled video' })).toHaveAttribute(
			'href',
			'http://testserver/view?m=notitle'
		);
	});

	it('shows each category with the emblem the film page uses', async () => {
		serve({
			list: () =>
				page([
					entry({ category: 'award', category_label: 'Award', title: 'Best Documentary' }),
					entry({
						uid: 'b3f1c2d4-0000-4000-8000-000000000009',
						category: 'featured',
						category_label: 'Featured In',
						title: 'Featured in a river newsletter',
					}),
				]),
		});
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });

		const emblem = (title) => within(rowFor(title)).getByTestId('category-emblem');
		expect(emblem('Best Documentary')).toHaveClass('bg-bg-emblem-amber');
		expect(emblem('Featured in a river newsletter')).toHaveClass('bg-bg-emblem-red');
	});

	it('shows the year when an entry has no event date', async () => {
		serve({
			list: () => page([entry({ category: 'award', title: 'Best Documentary', event_date: null, year: 2025 })]),
		});
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });

		expect(within(rowFor('Best Documentary')).getByText('2025')).toBeInTheDocument();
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
		const question = screen.getByRole('dialog', { name: 'Approve this entry?' });
		expect(question).toHaveTextContent(
			'“Screened at a youth climate forum in Vientiane” shows in the Community Impact section of the film page.'
		);
		expect(within(question).getByRole('button', { name: 'CANCEL' })).toHaveFocus();
		expect(requests.some((request) => request.method === 'PATCH')).toBe(false);
		await user.click(within(question).getByRole('button', { name: 'APPROVE' }));

		const status = await screen.findByRole('status');
		expect(status).toHaveTextContent('Approved “Screened at a youth climate forum in Vientiane”');
		// The question already asked, so the message offers no undo.
		expect(within(status).queryByRole('button', { name: 'UNDO' })).toBeNull();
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

	it('sends nothing when the question from a row is answered no', async () => {
		const user = userEvent.setup();
		const requests = serve();
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });
		const reject = screen.getByRole('button', { name: 'Reject Assigned in an environmental journalism seminar' });

		await user.click(reject);
		const question = screen.getByRole('dialog', { name: 'Reject this entry?' });
		expect(question).toHaveTextContent(
			'“Assigned in an environmental journalism seminar” stays off the film page.'
		);
		await user.click(within(question).getByRole('button', { name: 'CANCEL' }));

		expect(screen.queryByRole('dialog')).toBeNull();
		expect(reject).toHaveFocus();
		expect(requests.some((request) => request.method === 'PATCH')).toBe(false);
		expect(screen.queryByRole('button', { name: 'UNDO' })).toBeNull();
	});

	it('holds off reviewing a row until its status change is in', async () => {
		const user = userEvent.setup();
		const VIENTIANE = 'Screened at a youth climate forum in Vientiane';
		const held = heldPatch();
		serve({ list: () => page([entry(), SEMINAR]), patch: held.patch });
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });

		await setStatusFromRow(user, 'Approve', VIENTIANE);

		// The drawer would open the entry as it was before the change.
		expect(within(rowFor(VIENTIANE)).getByRole('button', { name: 'REVIEW' })).toBeDisabled();
		expect(screen.getByRole('button', { name: VIENTIANE })).toBeDisabled();
		expect(within(rowFor(SEMINAR.title)).getByRole('button', { name: 'REVIEW' })).toBeEnabled();
		held.finish();
		await screen.findByText(`Approved “${VIENTIANE}”`);
		expect(within(rowFor(VIENTIANE)).getByRole('button', { name: 'REVIEW' })).toBeEnabled();
		expect(screen.getByRole('button', { name: VIENTIANE })).toBeEnabled();
	});

	it('reports a status change that fails and leaves the row as it was', async () => {
		const user = userEvent.setup();
		serve({ patch: () => [500, { detail: 'Server error' }] });
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });

		await setStatusFromRow(user, 'Approve', 'Screened at a youth climate forum in Vientiane');

		expect(await screen.findByRole('alert')).toHaveTextContent(
			'Couldn’t approve “Screened at a youth climate forum in Vientiane”. Try again.'
		);
		expect(
			within(rowFor('Screened at a youth climate forum in Vientiane')).getByText('Waiting for approval')
		).toBeInTheDocument();
	});

	describe('a view chosen while a status change from a row is on its way', () => {
		const VIENTIANE = 'Screened at a youth climate forum in Vientiane';
		const ARTICLE = entry({
			uid: 'b3f1c2d4-0000-4000-8000-000000000010',
			title: 'Reviewed in a regional newsletter',
			category: 'article',
			category_label: 'Article or Review',
		});

		it('keeps the counts of the new view', async () => {
			const user = userEvent.setup();
			const held = heldPatch();
			serve({
				patch: held.patch,
				list: (url) =>
					url.searchParams.get('category') === 'article'
						? page([ARTICLE], { waiting_approval: 1, approved: 2, rejected: 0, all: 3 })
						: page([entry(), SEMINAR], { waiting_approval: 2, approved: 4, rejected: 1, all: 7 }),
			});
			renderPage();
			await screen.findByRole('table', { name: 'Impact entries' });

			await setStatusFromRow(user, 'Approve', VIENTIANE);
			await user.selectOptions(screen.getByRole('combobox', { name: 'Category' }), 'article');
			await screen.findByRole('button', { name: ARTICLE.title });
			held.finish();

			await screen.findByText(`Approved “${VIENTIANE}”`);
			expect(tabCounts()).toEqual(['Waiting for approval1', 'Approved2', 'Rejected0', 'All3']);
		});

		it('leaves the counts alone when the list already shows the change', async () => {
			const user = userEvent.setup();
			window.history.replaceState(null, '', '/manage/film-impact?status=all');
			const held = heldPatch();
			let allLists = 0;
			serve({
				patch: held.patch,
				list: (url) => {
					// The All tab sends no status.
					if (url.searchParams.has('status')) {
						return page([], { waiting_approval: 0, approved: 1, rejected: 0, all: 1 });
					}
					allLists += 1;
					// The reload after coming back reads the server after the approval committed.
					return allLists === 1
						? page([entry()], { waiting_approval: 1, approved: 0, rejected: 0, all: 1 })
						: page([entry({ status: 'approved' })], {
								waiting_approval: 0,
								approved: 1,
								rejected: 0,
								all: 1,
							});
				},
			});
			renderPage();
			await screen.findByRole('table', { name: 'Impact entries' });

			await setStatusFromRow(user, 'Approve', VIENTIANE);
			await user.click(screen.getByRole('tab', { name: /Waiting for approval/ }));
			await user.click(screen.getByRole('tab', { name: /All/ }));
			await waitFor(() =>
				expect(tabCounts()).toEqual(['Waiting for approval0', 'Approved1', 'Rejected0', 'All1'])
			);
			held.finish();

			await screen.findByText(`Approved “${VIENTIANE}”`);
			expect(tabCounts()).toEqual(['Waiting for approval0', 'Approved1', 'Rejected0', 'All1']);
		});

		it('loads the new view when the save lands before its first answer', async () => {
			const user = userEvent.setup();
			const held = heldPatch();
			let articleLists = 0;
			serve({
				patch: held.patch,
				list: (url) => {
					if (url.searchParams.get('category') !== 'article') return page([entry(), SEMINAR]);
					articleLists += 1;
					// The first answer is still on its way when the approval lands, and is dropped.
					return articleLists === 1 ? new Promise(() => {}) : page([ARTICLE]);
				},
			});
			renderPage();
			await screen.findByRole('table', { name: 'Impact entries' });

			await setStatusFromRow(user, 'Approve', VIENTIANE);
			await user.selectOptions(screen.getByRole('combobox', { name: 'Category' }), 'article');
			await waitFor(() => expect(articleLists).toBe(1));
			held.finish();

			expect(await screen.findByRole('button', { name: ARTICLE.title })).toBeInTheDocument();
			expect(screen.queryByRole('button', { name: VIENTIANE })).toBeNull();
		});
	});

	it('turns off approve and reject while the rows of the previous tab stay on screen', async () => {
		const user = userEvent.setup();
		const title = 'Screened at a youth climate forum in Vientiane';
		serve({
			list: (url) => (url.searchParams.get('status') === 'approved' ? new Promise(() => {}) : page([entry()])),
		});
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });
		expect(screen.getByRole('button', { name: `Approve ${title}` })).toBeEnabled();

		await user.click(screen.getByRole('tab', { name: /Approved/ }));

		await waitFor(() => expect(screen.getByRole('button', { name: `Approve ${title}` })).toBeDisabled());
		expect(screen.getByRole('button', { name: `Reject ${title}` })).toBeDisabled();
	});

	it('offers approve and reject only on entries that wait for approval', async () => {
		serve({ list: () => page([entry({ status: 'approved', status_label: 'Approved' })]) });
		renderPage();
		await screen.findByRole('table', { name: 'Impact entries' });

		const row = rowFor('Screened at a youth climate forum in Vientiane');
		expect(within(row).queryByRole('button', { name: /^Approve/ })).toBeNull();
		expect(within(row).queryByRole('button', { name: /^Reject/ })).toBeNull();
		expect(within(row).getByRole('button', { name: 'REVIEW' })).toBeInTheDocument();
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

	it('keeps an old edit link in the URL while it goes back to page 1', async () => {
		const editPath = `/manage/film-impact/${SEMINAR.uid}/edit`;
		window.history.replaceState(null, '', `${editPath}?page=3`);
		serve({
			list: (url) =>
				url.searchParams.get('page') === '3' ? [404, { detail: 'Invalid page.' }] : page([entry()]),
			detail: (uid) => (uid === SEMINAR.uid ? [200, SEMINAR] : [404, { detail: 'Not found.' }]),
		});

		renderPage({ openUid: SEMINAR.uid });

		await screen.findByRole('dialog', { name: 'Review entry' });
		await waitFor(() => expect(new URLSearchParams(window.location.search).has('page')).toBe(false));
		// A reload still opens the entry; closing the drawer moves to the list.
		expect(window.location.pathname).toBe(editPath);
	});

	describe('review drawer', () => {
		const VIENTIANE = 'Screened at a youth climate forum in Vientiane';

		async function openReview(user, title = VIENTIANE) {
			await screen.findByRole('table', { name: 'Impact entries' });
			await user.click(within(rowFor(title)).getByRole('button', { name: 'REVIEW' }));
			return screen.findByRole('dialog', { name: 'Review entry' });
		}

		// Sends the form with one of its actions, then answers yes in the dialog that asks first.
		async function submitWith(user, drawer, action) {
			await user.click(within(drawer).getByRole('button', { name: action }));
			const question = screen.getByRole('dialog', { name: /\?$/ });
			await user.click(within(question).getByRole('button', { name: action }));
		}

		it('shows the entry with its film, submitter, dates and the fields of its category', async () => {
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
			expect(within(drawer).getByRole('link', { name: 'https://example.org/forum' })).toHaveAttribute(
				'href',
				'https://example.org/forum'
			);
			expect(within(drawer).getByRole('radio', { name: /^Screening/ })).toBeChecked();
			expect(within(drawer).getByRole('textbox', { name: 'Event or Festival Name' })).toHaveValue(VIENTIANE);
			expect(within(drawer).getByRole('textbox', { name: 'Year' })).toHaveValue('2026');
			expect(within(drawer).getByRole('textbox', { name: 'City' })).toHaveValue('Vientiane');
			expect(within(drawer).getByRole('textbox', { name: 'Who organised it?' })).toHaveValue(
				'Mekong Youth Network'
			);
			expect(within(drawer).getByRole('textbox', { name: /^Anything else to share/ })).toHaveValue(
				'Shown to about forty students.'
			);
			expect(within(drawer).getByRole('textbox', { name: /^Link/ })).toHaveValue('https://example.org/forum');
			expect(
				within(drawer)
					.getAllByRole('button', { name: /^(DELETE|SAVE CHANGES|REJECT|APPROVE)$/ })
					.map((button) => button.textContent)
			).toEqual(['SAVE CHANGES', 'REJECT', 'APPROVE', 'DELETE']);
		});

		it('keeps the category of the entry', async () => {
			const user = userEvent.setup();
			serve();
			renderPage();

			const drawer = await openReview(user);

			expect(within(drawer).getByRole('radio', { name: /^Recognition/ })).toBeDisabled();
			expect(within(drawer).getByRole('radio', { name: /^Article or Review/ })).toBeDisabled();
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
			expect(within(rowFor(VIENTIANE)).getByRole('button', { name: 'REVIEW' })).toHaveFocus();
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

		it('saves the changes after asking, and shows who saved them', async () => {
			const user = userEvent.setup();
			const requests = serve();
			renderPage();
			const drawer = await openReview(user);
			const organiser = within(drawer).getByRole('textbox', { name: 'Who organised it?' });
			await user.clear(organiser);
			await user.type(organiser, 'Mekong Youth Collective');

			await user.click(within(drawer).getByRole('button', { name: 'SAVE CHANGES' }));
			const question = screen.getByRole('dialog', { name: 'Save changes?' });
			expect(within(question).getByRole('button', { name: 'CANCEL' })).toHaveFocus();
			expect(requests.some((request) => request.method === 'PATCH')).toBe(false);
			await user.click(within(question).getByRole('button', { name: 'SAVE CHANGES' }));

			expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
			expect(requests.at(-1).method).toBe('PATCH');
			expect(requests.at(-1).body).toEqual({
				category: 'screening',
				title: VIENTIANE,
				year: 2026,
				is_online: false,
				city: 'Vientiane',
				country: 'LA',
				organiser: 'Mekong Youth Collective',
				organiser_private: false,
				details: 'Shown to about forty students.',
				url: 'https://example.org/forum',
			});
			expect(within(drawer).getByText('site_admin · 7 Dec 2026')).toBeInTheDocument();
		});

		it('sends nothing when the question is answered no', async () => {
			const user = userEvent.setup();
			const requests = serve();
			renderPage();
			const drawer = await openReview(user);

			await user.click(within(drawer).getByRole('button', { name: 'APPROVE' }));
			const question = screen.getByRole('dialog', { name: 'Approve this entry?' });
			await user.click(within(question).getByRole('button', { name: 'CANCEL' }));

			expect(screen.queryByRole('dialog', { name: /\?$/ })).toBeNull();
			expect(within(drawer).getByRole('button', { name: 'APPROVE' })).toHaveFocus();
			expect(requests.some((request) => request.method === 'PATCH')).toBe(false);
		});

		it('checks the required fields before asking', async () => {
			const user = userEvent.setup();
			const requests = serve();
			renderPage();
			const drawer = await openReview(user);

			await user.clear(within(drawer).getByRole('textbox', { name: 'Event or Festival Name' }));
			await user.click(within(drawer).getByRole('button', { name: 'SAVE CHANGES' }));

			expect(within(drawer).getByText('This field is required.')).toBeInTheDocument();
			expect(screen.queryByRole('dialog', { name: /\?$/ })).toBeNull();
			expect(requests.some((request) => request.method === 'PATCH')).toBe(false);
		});

		it('reloads the list when an edit can move the entry out of the active filters', async () => {
			const user = userEvent.setup();
			window.history.replaceState(null, '', '/manage/film-impact?search=forum');
			const renamed = { ...entry(), title: 'Harbour screening', ...SAVED_BY_MANAGER };
			let edited = false;
			const requests = serve({
				list: () =>
					edited
						? page([], { waiting_approval: 0, approved: 2, rejected: 0, all: 2 })
						: page([entry()], { waiting_approval: 1, approved: 2, rejected: 0, all: 3 }),
				detail: () => [200, renamed],
				patch: () => {
					edited = true;
					return [200, renamed];
				},
			});
			renderPage();
			const drawer = await openReview(user);
			const title = within(drawer).getByRole('textbox', { name: 'Event or Festival Name' });
			await user.clear(title);
			await user.type(title, 'Harbour screening');

			await submitWith(user, drawer, 'SAVE CHANGES');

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

		it('shows what the server saved when it stores a value differently', async () => {
			const user = userEvent.setup();
			// The server drops markup from text fields.
			serve({
				patch: (current, body) => [
					200,
					{ ...current, ...body, title: body.title.replace(/<[^>]+>/g, ''), ...SAVED_BY_MANAGER },
				],
			});
			renderPage();
			const drawer = await openReview(user);
			await user.type(within(drawer).getByRole('textbox', { name: 'Event or Festival Name' }), ' <b>live</b>');

			await submitWith(user, drawer, 'SAVE CHANGES');

			expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
			expect(within(drawer).getByRole('textbox', { name: 'Event or Festival Name' })).toHaveValue(
				`${VIENTIANE} live`
			);
			await user.keyboard('{Escape}');
			expect(screen.queryByRole('dialog', { name: 'Discard your changes?' })).toBeNull();
		});

		it('shows a server error next to its field', async () => {
			const user = userEvent.setup();
			serve({ patch: () => [400, { organiser: ['Name the group that organised it.'] }] });
			renderPage();
			const drawer = await openReview(user);

			await submitWith(user, drawer, 'SAVE CHANGES');

			expect(await within(drawer).findByText('Name the group that organised it.')).toBeInTheDocument();
			const organiser = within(drawer).getByRole('textbox', { name: 'Who organised it?' });
			expect(organiser).toHaveAttribute('aria-invalid', 'true');
			// Focus stays on the field the form marked, once the save has settled.
			await new Promise((resolve) => setTimeout(resolve, 20));
			expect(organiser).toHaveFocus();
		});

		it('approves from the drawer and saves the edits with it', async () => {
			const user = userEvent.setup();
			const requests = serve({
				list: () => page([entry(), SEMINAR], { waiting_approval: 2, approved: 4, rejected: 1, all: 7 }),
			});
			renderPage();
			const drawer = await openReview(user);
			await user.type(within(drawer).getByRole('textbox', { name: /^Anything else to share/ }), ' Then a talk.');

			await submitWith(user, drawer, 'APPROVE');

			expect(await within(drawer).findByText('Approved. It now shows on the film page.')).toBeInTheDocument();
			expect(requests.at(-1).body).toMatchObject({
				details: 'Shown to about forty students. Then a talk.',
				status: 'approved',
			});
			expect(within(drawer).getByText('Approved')).toBeInTheDocument();
			expect(within(drawer).queryByRole('button', { name: 'APPROVE' })).toBeNull();
			expect(screen.getAllByRole('tab', { hidden: true }).map((tab) => tab.textContent)).toEqual([
				'Waiting for approval1',
				'Approved5',
				'Rejected1',
				'All7',
			]);
		});

		it('rejects from the drawer', async () => {
			const user = userEvent.setup();
			const requests = serve();
			renderPage();
			const drawer = await openReview(user);

			await submitWith(user, drawer, 'REJECT');

			expect(
				await within(drawer).findByText('Rejected. The submitter’s entry stays hidden.')
			).toBeInTheDocument();
			expect(requests.at(-1).body).toMatchObject({ status: 'rejected' });
			expect(within(drawer).queryByRole('button', { name: 'REJECT' })).toBeNull();
		});

		it('edits an entry of an older category with the fields it has', async () => {
			const user = userEvent.setup();
			serve();
			renderPage();

			const drawer = await openReview(user, 'Assigned in an environmental journalism seminar');

			expect(within(drawer).queryByRole('radiogroup')).toBeNull();
			expect(
				within(drawer).getByText(
					'Academic Usage is no longer offered for new entries, so the category can’t be changed.'
				)
			).toBeInTheDocument();
			expect(within(drawer).getByRole('textbox', { name: 'Title' })).toHaveValue(
				'Assigned in an environmental journalism seminar'
			);
			expect(within(drawer).getByLabelText('Event date')).toHaveValue('2026-11-10');
			expect(within(drawer).getByRole('textbox', { name: /^Details/ })).toHaveValue(
				'Shown to about forty students.'
			);
		});

		it.each([
			['featured', 'Featured In'],
			['saves', 'Saves & Playlists'],
			['academic', 'Academic Usage'],
			['curated', 'Curated Into'],
		])('opens and saves an entry made before the impact form in %s', async (category, label) => {
			const user = userEvent.setup();
			// Entries made before the impact form have an event date and none of the newer fields.
			const OLD = entry({
				category,
				category_label: label,
				title: `An old ${label} entry`,
				year: null,
				event_date: '2024-05-02',
				city: '',
				country: '',
				organiser: '',
				url: '',
			});
			const requests = serve({ list: () => page([OLD]) });
			renderPage();

			const drawer = await openReview(user, OLD.title);
			expect(
				within(drawer).getByText(
					`${label} is no longer offered for new entries, so the category can’t be changed.`
				)
			).toBeInTheDocument();
			await user.type(within(drawer).getByRole('textbox', { name: 'Title' }), ' (2024)');
			await submitWith(user, drawer, 'SAVE CHANGES');

			expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
			expect(requests.at(-1).body).toEqual({
				title: `An old ${label} entry (2024)`,
				event_date: '2024-05-02',
				url: '',
				details: 'Shown to about forty students.',
			});
		});

		it('saves an older entry after asking', async () => {
			const user = userEvent.setup();
			const requests = serve();
			renderPage();
			const drawer = await openReview(user, 'Assigned in an environmental journalism seminar');
			await user.type(within(drawer).getByRole('textbox', { name: 'Title' }), ' (2026)');

			await submitWith(user, drawer, 'SAVE CHANGES');

			expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
			expect(requests.at(-1).body).toEqual({
				title: 'Assigned in an environmental journalism seminar (2026)',
				event_date: '2026-11-10',
				url: '',
				details: 'Shown to about forty students.',
			});
		});

		it('checks an older entry’s title before asking', async () => {
			const user = userEvent.setup();
			const requests = serve();
			renderPage();
			const drawer = await openReview(user, 'Assigned in an environmental journalism seminar');

			await user.clear(within(drawer).getByRole('textbox', { name: 'Title' }));
			await user.click(within(drawer).getByRole('button', { name: 'SAVE CHANGES' }));

			expect(within(drawer).getByText('This field is required.')).toBeInTheDocument();
			expect(screen.queryByRole('dialog', { name: /\?$/ })).toBeNull();
			expect(requests.some((request) => request.method === 'PATCH')).toBe(false);
		});

		it('edits a screening added before the impact form with the fields it has', async () => {
			const user = userEvent.setup();
			const OLD_SCREENING = entry({ year: null, event_date: '2025-03-01', city: '', country: '', organiser: '' });
			const requests = serve({ list: () => page([OLD_SCREENING]) });
			renderPage();
			const drawer = await openReview(user);

			expect(
				within(drawer).getByText(
					'This entry is missing details the current form requires, so it keeps the fields it has.'
				)
			).toBeInTheDocument();
			await user.type(within(drawer).getByRole('textbox', { name: 'Title' }), ' (2025)');
			await submitWith(user, drawer, 'SAVE CHANGES');

			expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
			expect(requests.at(-1).body).toEqual({
				title: `${VIENTIANE} (2025)`,
				event_date: '2025-03-01',
				url: 'https://example.org/forum',
				details: 'Shown to about forty students.',
			});
		});

		it('edits a screening with a year but missing details with the fields it has', async () => {
			const user = userEvent.setup();
			// Django admin can give an older screening a year without its city, country or organiser.
			const PARTIAL = entry({ year: 2025, event_date: '2025-03-01', city: '', country: '', organiser: '' });
			const requests = serve({ list: () => page([PARTIAL]) });
			renderPage();
			const drawer = await openReview(user);

			expect(
				within(drawer).getByText(
					'This entry is missing details the current form requires, so it keeps the fields it has.'
				)
			).toBeInTheDocument();
			await user.type(within(drawer).getByRole('textbox', { name: 'Title' }), ' (2025)');
			await submitWith(user, drawer, 'SAVE CHANGES');

			expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
			expect(requests.at(-1).body).toEqual({
				title: `${VIENTIANE} (2025)`,
				event_date: '2025-03-01',
				url: 'https://example.org/forum',
				details: 'Shown to about forty students.',
			});
		});

		describe('a save that comes back with the fields the impact form requires', () => {
			// Someone filled the missing fields in Django admin while the manager fixed the title.
			const PARTIAL = entry({ year: 2025, event_date: '2025-03-01', city: '', country: '', organiser: '' });
			const FILLED = { city: 'Vientiane', country: 'LA', organiser: 'Mekong Youth Network' };
			const note = 'This entry is missing details the current form requires, so it keeps the fields it has.';

			it('keeps the form and the draft typed while the save was on its way', async () => {
				const user = userEvent.setup();
				let finish;
				serve({
					list: () => page([PARTIAL]),
					patch: (current, body) =>
						new Promise((resolve) => {
							finish = () => resolve([200, { ...current, ...body, ...FILLED, ...SAVED_BY_MANAGER }]);
						}),
				});
				renderPage();
				const drawer = await openReview(user);
				const title = within(drawer).getByRole('textbox', { name: 'Title' });
				await user.type(title, ' (2025)');
				await submitWith(user, drawer, 'SAVE CHANGES');
				await waitFor(() => expect(finish).toBeTypeOf('function'));
				await user.type(title, ' again');
				finish();

				expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
				expect(within(drawer).getByText(note)).toBeInTheDocument();
				expect(within(drawer).getByRole('textbox', { name: 'Title' })).toHaveValue(`${VIENTIANE} (2025) again`);
			});

			it('moves to the impact form once the save is in', async () => {
				const user = userEvent.setup();
				serve({
					list: () => page([PARTIAL]),
					patch: (current, body) => [200, { ...current, ...body, ...FILLED, ...SAVED_BY_MANAGER }],
				});
				renderPage();
				const drawer = await openReview(user);
				await user.type(within(drawer).getByRole('textbox', { name: 'Title' }), ' (2025)');
				await submitWith(user, drawer, 'SAVE CHANGES');

				expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
				expect(within(drawer).queryByText(note)).toBeNull();
				expect(within(drawer).getByLabelText('City')).toHaveValue('Vientiane');
			});
		});

		it('saves an older entry that has a year and no event date without asking for a date', async () => {
			const user = userEvent.setup();
			const DATELESS = { ...SEMINAR, event_date: null, year: 2026 };
			const requests = serve({ list: () => page([entry(), DATELESS]) });
			renderPage();
			const drawer = await openReview(user, 'Assigned in an environmental journalism seminar');
			await user.type(within(drawer).getByRole('textbox', { name: 'Title' }), ' (2026)');

			await submitWith(user, drawer, 'SAVE CHANGES');

			expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
			expect(requests.at(-1).body).toEqual({
				title: 'Assigned in an environmental journalism seminar (2026)',
				event_date: null,
				url: '',
				details: 'Shown to about forty students.',
			});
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

			await user.click(within(drawer).getByRole('button', { name: 'DELETE' }));
			const question = screen.getByRole('dialog', { name: 'Delete this entry?' });
			expect(question).toHaveTextContent('It disappears from the film page too. This can’t be undone.');
			expect(within(question).getByRole('button', { name: 'CANCEL' })).toHaveFocus();
			await user.click(within(question).getByRole('button', { name: 'CANCEL' }));
			expect(screen.queryByRole('dialog', { name: /\?$/ })).toBeNull();
			expect(within(drawer).getByRole('button', { name: 'DELETE' })).toHaveFocus();
			expect(requests.some((request) => request.method === 'DELETE')).toBe(false);

			await submitWith(user, drawer, 'DELETE');

			await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
			const removal = requests.find((request) => request.method === 'DELETE');
			expect(removal.url.pathname).toBe(`${CONFIG.apiUrl}/${entry().uid}`);
			expect(screen.queryByRole('button', { name: VIENTIANE })).toBeNull();
			expect(screen.getByRole('status')).toHaveTextContent(`Deleted “${VIENTIANE}”`);
			expect(
				await screen.findByRole('button', { name: 'Open-air screening at a fishing cooperative' })
			).toBeInTheDocument();
			expect(tabCounts()).toEqual(['Waiting for approval2', 'Approved4', 'Rejected1', 'All7']);
			expect(screen.getByText('Showing 2 of 2 entries')).toBeInTheDocument();
		});

		it('holds off a row whose status change is on its way while another entry saves', async () => {
			const user = userEvent.setup();
			const held = heldPatch();
			serve({
				// The approval below waits; the other entry's save answers at once.
				patch: (current, body) =>
					current.uid === entry().uid
						? held.patch(current, body)
						: [200, { ...current, ...body, ...SAVED_BY_MANAGER }],
			});
			renderPage();
			await screen.findByRole('table', { name: 'Impact entries' });
			await setStatusFromRow(user, 'Approve', VIENTIANE);

			const drawer = await openReview(user, SEMINAR.title);
			await user.type(within(drawer).getByRole('textbox', { name: 'Title' }), ' (2026)');
			await submitWith(user, drawer, 'SAVE CHANGES');
			expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
			await user.click(within(drawer).getByRole('button', { name: 'Close review panel' }));
			await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

			expect(within(rowFor(VIENTIANE)).getByRole('button', { name: 'REVIEW' })).toBeDisabled();
			expect(screen.getByRole('button', { name: VIENTIANE })).toBeDisabled();
			expect(screen.getByRole('button', { name: `Reject ${VIENTIANE}` })).toBeDisabled();
			held.finish();
			expect(await screen.findByText(`Approved “${VIENTIANE}”`)).toBeInTheDocument();
			expect(within(rowFor(VIENTIANE)).getByRole('button', { name: 'REVIEW' })).toBeEnabled();
		});

		it('keeps a status change and refills the page when a list reload that started before it answers after it', async () => {
			const user = userEvent.setup();
			const FILLER = entry({
				uid: 'b3f1c2d4-0000-4000-8000-000000000003',
				title: 'Featured in a Mekong news digest',
			});
			let lists = 0;
			let answerReload;
			serve({
				list: () => {
					lists += 1;
					if (lists === 1)
						return page([entry(), SEMINAR], { waiting_approval: 2, approved: 4, rejected: 1, all: 7 });
					// The reload after the delete reads the server before the approval below.
					if (lists === 2)
						return new Promise((resolve) => {
							answerReload = () =>
								resolve(
									page([SEMINAR, FILLER], { waiting_approval: 2, approved: 4, rejected: 1, all: 7 })
								);
						});
					// A reload after the approval reads the server after it, with the row that refills the page.
					return page([SEMINAR_APPROVED, FILLER], { waiting_approval: 1, approved: 5, rejected: 1, all: 7 });
				},
			});
			renderPage();
			const drawer = await openReview(user);
			await submitWith(user, drawer, 'DELETE');
			await waitFor(() => expect(answerReload).toBeTypeOf('function'));

			await setStatusFromRow(user, 'Approve', 'Assigned in an environmental journalism seminar');
			await screen.findByText('Approved “Assigned in an environmental journalism seminar”');
			answerReload();
			// Give the old answer time to arrive; it must not bring the row back to waiting.
			await new Promise((resolve) => setTimeout(resolve, 50));

			expect(
				within(rowFor('Assigned in an environmental journalism seminar')).getByText('Approved')
			).toBeInTheDocument();
			expect(await screen.findByText('Featured in a Mekong news digest')).toBeInTheDocument();
			expect(tabCounts()).toEqual(['Waiting for approval1', 'Approved5', 'Rejected1', 'All7']);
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

			await submitWith(user, drawer, 'DELETE');

			await waitFor(() =>
				expect(tabCounts()).toEqual(['Waiting for approval1', 'Approved4', 'Rejected1', 'All6'])
			);
		});

		it('keeps the drawer open when a delete fails', async () => {
			const user = userEvent.setup();
			serve({ remove: () => [500, null] });
			renderPage();
			const drawer = await openReview(user);

			await submitWith(user, drawer, 'DELETE');

			expect(await within(drawer).findByText('The entry wasn’t deleted. Try again.')).toBeInTheDocument();
			expect(screen.getByRole('dialog', { name: 'Review entry' })).toBeInTheDocument();
		});

		it('asks before closing with unsaved changes', async () => {
			const user = userEvent.setup();
			const requests = serve();
			renderPage();
			const drawer = await openReview(user);
			const title = within(drawer).getByRole('textbox', { name: 'Event or Festival Name' });
			await user.type(title, ' and a river walk');

			await user.keyboard('{Escape}');
			const question = screen.getByRole('dialog', { name: 'Discard your changes?' });
			expect(within(question).getByRole('button', { name: 'KEEP EDITING' })).toHaveFocus();
			await user.click(within(question).getByRole('button', { name: 'KEEP EDITING' }));
			expect(title).toHaveValue(`${VIENTIANE} and a river walk`);

			// Escape answers the question, not the drawer under it.
			await user.click(within(drawer).getByRole('button', { name: 'Close review panel' }));
			await user.keyboard('{Escape}');
			expect(screen.queryByRole('dialog', { name: /\?$/ })).toBeNull();
			expect(screen.getByRole('dialog', { name: 'Review entry' })).toBeInTheDocument();

			await user.click(within(drawer).getByRole('button', { name: 'Close review panel' }));
			const discard = screen.getByRole('dialog', { name: 'Discard your changes?' });
			await user.click(within(discard).getByRole('button', { name: 'DISCARD CHANGES' }));

			await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
			// The list is usable again once the drawer and its question close together.
			expect(screen.getByRole('button', { name: VIENTIANE })).toBeInTheDocument();
			expect(requests.some((request) => request.method === 'PATCH')).toBe(false);
		});

		it('stays open while a save is on its way', async () => {
			const user = userEvent.setup();
			const held = heldPatch();
			serve({ patch: held.patch });
			renderPage();
			const drawer = await openReview(user);
			await user.type(
				within(drawer).getByRole('textbox', { name: 'Event or Festival Name' }),
				' and a river walk'
			);

			await submitWith(user, drawer, 'SAVE CHANGES');
			await user.keyboard('{Escape}');

			expect(screen.getByRole('dialog', { name: 'Review entry' })).toBeInTheDocument();
			expect(screen.queryByRole('dialog', { name: /\?$/ })).toBeNull();
			held.finish();
			expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
		});

		it('keeps an edit typed while a save is on its way, with focus in it, and still asks before dropping it', async () => {
			const user = userEvent.setup();
			const held = heldPatch();
			serve({ patch: held.patch });
			renderPage();
			const drawer = await openReview(user);
			const title = within(drawer).getByRole('textbox', { name: 'Event or Festival Name' });
			const details = within(drawer).getByRole('textbox', { name: /^Anything else to share/ });
			await user.type(title, ' and a river walk');
			await submitWith(user, drawer, 'SAVE CHANGES');

			await user.type(details, ' Then tea.');
			held.finish();

			expect(await within(drawer).findByText('Changes saved.')).toBeInTheDocument();
			expect(title).toHaveValue(`${VIENTIANE} and a river walk`);
			expect(details).toHaveValue('Shown to about forty students. Then tea.');
			await new Promise((resolve) => setTimeout(resolve, 20));
			expect(details).toHaveFocus();
			await user.keyboard('{Escape}');
			expect(screen.getByRole('dialog', { name: 'Discard your changes?' })).toBeInTheDocument();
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
			expect(within(drawer).getByRole('textbox', { name: 'Title' })).toHaveValue(
				'Assigned in an environmental journalism seminar'
			);
			expect(requests.some((request) => request.url.pathname === `${CONFIG.apiUrl}/${SEMINAR.uid}`)).toBe(true);

			await user.click(within(drawer).getByRole('button', { name: 'Close review panel' }));

			await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
			expect(window.location.pathname).toBe('/manage/film-impact');
		});

		it('keeps an old edit link in the URL when a search starts while its entry loads', async () => {
			const user = userEvent.setup();
			const editPath = `/manage/film-impact/${SEMINAR.uid}/edit`;
			window.history.replaceState(null, '', editPath);
			let answerDetail;
			const requests = serve({
				list: () => page([entry()]),
				detail: () =>
					new Promise((resolve) => {
						answerDetail = () => resolve([200, SEMINAR]);
					}),
			});
			renderPage({ openUid: SEMINAR.uid });
			await screen.findByRole('table', { name: 'Impact entries' });
			await waitFor(() => expect(answerDetail).toBeTypeOf('function'));

			// The search waits a moment after typing, so it lands while the entry still loads.
			await user.type(screen.getByRole('searchbox', { name: 'Search' }), 'forum');
			await waitFor(() => expect(requests.at(-1).url.searchParams.get('search')).toBe('forum'));
			answerDetail();

			await screen.findByRole('dialog', { name: 'Review entry' });
			expect(window.location.pathname).toBe(editPath);
			expect(new URLSearchParams(window.location.search).get('search')).toBe('forum');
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

		it('keeps the drawer and its draft when a list reload drops the entry', async () => {
			const user = userEvent.setup();
			let answerSearch;
			const requests = serve({
				list: (url) =>
					url.searchParams.get('search')
						? new Promise((resolve) => {
								answerSearch = () => resolve(page([SEMINAR]));
							})
						: page([entry(), SEMINAR]),
				detail: (uid) => (uid === entry().uid ? [200, entry()] : [404, { detail: 'Not found.' }]),
			});
			renderPage();
			await screen.findByRole('table', { name: 'Impact entries' });
			await user.type(screen.getByRole('searchbox', { name: 'Search' }), 'seminar');
			const drawer = await openReview(user);
			const title = within(drawer).getByRole('textbox', { name: 'Event or Festival Name' });
			await user.type(title, ' and a river walk');

			await waitFor(() => expect(answerSearch).toBeTypeOf('function'));
			answerSearch();
			await waitFor(() =>
				expect(requests.some((request) => request.url.pathname === `${CONFIG.apiUrl}/${entry().uid}`)).toBe(
					true
				)
			);
			await new Promise((resolve) => setTimeout(resolve, 20));

			const stillOpen = screen.getByRole('dialog', { name: 'Review entry' });
			expect(within(stillOpen).getByRole('textbox', { name: 'Event or Festival Name' })).toHaveValue(
				`${VIENTIANE} and a river walk`
			);
		});

		it('keeps a saved status when the entry’s own request answers after the save', async () => {
			const user = userEvent.setup();
			let answerSearch;
			let answerDetail;
			serve({
				list: (url) =>
					url.searchParams.get('search')
						? new Promise((resolve) => {
								answerSearch = () => resolve(page([SEMINAR]));
							})
						: page([entry(), SEMINAR]),
				// The entry's own request reads the server before the approval below.
				detail: () =>
					new Promise((resolve) => {
						answerDetail = () => resolve([200, entry()]);
					}),
			});
			renderPage();
			await screen.findByRole('table', { name: 'Impact entries' });
			await user.type(screen.getByRole('searchbox', { name: 'Search' }), 'seminar');
			const drawer = await openReview(user);
			await waitFor(() => expect(answerSearch).toBeTypeOf('function'));
			answerSearch();
			await waitFor(() => expect(answerDetail).toBeTypeOf('function'));

			await submitWith(user, drawer, 'APPROVE');
			expect(await within(drawer).findByText('Approved. It now shows on the film page.')).toBeInTheDocument();
			answerDetail();
			await new Promise((resolve) => setTimeout(resolve, 20));

			expect(within(drawer).getByText('Approved')).toBeInTheDocument();
			expect(within(drawer).queryByText('Waiting for approval')).toBeNull();
		});

		it('reloads the counts after saving an entry that is not in the list', async () => {
			const user = userEvent.setup();
			window.history.replaceState(null, '', `/manage/film-impact/${SEMINAR.uid}/edit`);
			let lists = 0;
			serve({
				list: () => {
					lists += 1;
					return lists === 1
						? page([entry()], { waiting_approval: 1, approved: 0, rejected: 0, all: 1 })
						: page([entry()], { waiting_approval: 1, approved: 1, rejected: 0, all: 2 });
				},
				detail: (uid) => (uid === SEMINAR.uid ? [200, SEMINAR] : [404, { detail: 'Not found.' }]),
			});
			renderPage({ openUid: SEMINAR.uid });
			const drawer = await screen.findByRole('dialog', { name: 'Review entry' });

			await submitWith(user, drawer, 'APPROVE');

			// The tabs sit behind the open drawer.
			const counts = () => screen.getAllByRole('tab', { hidden: true }).map((tab) => tab.textContent);
			await waitFor(() => expect(counts()).toEqual(['Waiting for approval1', 'Approved1', 'Rejected0', 'All2']));
		});

		it('opens the entry of an old edit link when the list fails to load', async () => {
			window.history.replaceState(null, '', `/manage/film-impact/${SEMINAR.uid}/edit`);
			serve({
				list: () => [500, { detail: 'Server error' }],
				detail: (uid) => (uid === SEMINAR.uid ? [200, SEMINAR] : [404, { detail: 'Not found.' }]),
			});

			renderPage({ openUid: SEMINAR.uid });

			const drawer = await screen.findByRole('dialog', { name: 'Review entry' });
			expect(within(drawer).getByRole('textbox', { name: 'Title' })).toHaveValue(
				'Assigned in an environmental journalism seminar'
			);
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
			await user.click(screen.getByRole('button', { name: 'TRY AGAIN' }));

			const drawer = await screen.findByRole('dialog', { name: 'Review entry' });
			expect(within(drawer).getByRole('textbox', { name: 'Title' })).toHaveValue(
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

		it('does nothing when a copy fails after the drawer has closed', async () => {
			const user = userEvent.setup();
			serve();
			renderPage();
			const drawer = await openReview(user);
			let failCopy;
			vi.spyOn(navigator.clipboard, 'writeText').mockReturnValue(
				new Promise((_resolve, reject) => {
					failCopy = () => reject(new Error('Not allowed'));
				})
			);
			const failures = [];
			const onRejection = (reason) => failures.push(reason);
			process.on('unhandledRejection', onRejection);

			await user.click(within(drawer).getByRole('button', { name: 'Copy link' }));
			await user.click(within(drawer).getByRole('button', { name: 'Close review panel' }));
			await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
			failCopy();
			await new Promise((resolve) => setTimeout(resolve, 20));
			process.off('unhandledRejection', onRejection);

			expect(failures).toEqual([]);
			expect(window.getSelection().toString()).toBe('');
		});
	});
});
