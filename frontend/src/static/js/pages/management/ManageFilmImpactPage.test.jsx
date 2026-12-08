import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ManageFilmImpactPage } from './ManageFilmImpactPage';

vi.mock('../_Page', () => ({
	Page: class Page extends React.Component {
		render() {
			return this.pageContent();
		}
	},
}));

vi.mock('../components/MediaListWrapper', () => ({
	MediaListWrapper: ({ title, children }) => <section aria-label={title}>{children}</section>,
}));

vi.mock('../../contexts/ApiUrlContext', () => ({
	default: { _currentValue: { manage: { filmImpact: '/api/v1/manage_film_impact' } } },
}));

vi.mock('../../functions/getCSRFToken', () => ({ default: () => 'csrf-token' }));

const UID = '3f2b8c1e-0000-4000-8000-000000000001';

const AWARD_ENTRY = {
	uid: UID,
	title: 'Best Documentary',
	category: 'award',
	category_label: 'Award',
	details: '',
	status: 'waiting_approval',
	event_date: '2026-05-29',
	url: '',
	media: { title: 'Sea Songs' },
	user: { username: 'viewer', name: 'Viewer' },
};

function jsonResponse(body, { ok = true } = {}) {
	return Promise.resolve({ ok, json: () => Promise.resolve(body) });
}

describe('ManageFilmImpactPage edit form', () => {
	beforeEach(() => {
		window.history.pushState({}, '', `/manage/film-impact/${UID}/edit`);
	});

	afterEach(() => {
		window.history.pushState({}, '', '/');
		vi.unstubAllGlobals();
	});

	it('shows the category without letting moderators change it', async () => {
		vi.stubGlobal(
			'fetch',
			vi.fn(() => jsonResponse(AWARD_ENTRY))
		);

		render(<ManageFilmImpactPage />);

		const category = await screen.findByLabelText('Category');
		expect(category).toBeDisabled();
		expect(category).toHaveDisplayValue('Award');
		expect(screen.getByText(/Category details can be changed in the Django admin/)).toBeVisible();
	});

	it('shows server errors for fields the form does not display', async () => {
		const user = userEvent.setup();
		const fetchMock = vi
			.fn()
			.mockImplementationOnce(() => jsonResponse(AWARD_ENTRY))
			.mockImplementationOnce(() =>
				jsonResponse(
					{ year: ['This field is required.'], award_result: ['This field is required.'] },
					{ ok: false }
				)
			);
		vi.stubGlobal('fetch', fetchMock);

		render(<ManageFilmImpactPage />);

		await user.click(await screen.findByRole('button', { name: 'Save' }));

		const alert = await screen.findByRole('alert');
		expect(alert).toHaveTextContent('year: This field is required.');
		expect(alert).toHaveTextContent('award result: This field is required.');
		await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
	});

	it('shows the year and saves an entry that has no exact event date', async () => {
		const user = userEvent.setup();
		const yearOnlyEntry = { ...AWARD_ENTRY, event_date: null, year: 2025 };
		const fetchMock = vi
			.fn()
			.mockImplementationOnce(() => jsonResponse(yearOnlyEntry))
			.mockImplementationOnce(() => jsonResponse(yearOnlyEntry));
		vi.stubGlobal('fetch', fetchMock);

		render(<ManageFilmImpactPage />);

		const eventDate = await screen.findByLabelText('Event date');
		expect(screen.getByText('Year: 2025')).toBeVisible();
		expect(eventDate).toHaveValue('');
		expect(eventDate).not.toBeRequired();

		await user.click(screen.getByRole('button', { name: 'Save' }));

		await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
		expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toMatchObject({ event_date: null });
	});
});

describe('ManageFilmImpactPage list', () => {
	beforeEach(() => {
		window.history.pushState({}, '', '/manage/film-impact');
	});

	afterEach(() => {
		window.history.pushState({}, '', '/');
		vi.unstubAllGlobals();
	});

	it('shows the year for an entry that has no exact event date', async () => {
		vi.stubGlobal(
			'fetch',
			vi.fn(() =>
				jsonResponse({
					count: 2,
					next: null,
					previous: null,
					results: [
						{
							...AWARD_ENTRY,
							edit_url: `/manage/film-impact/${UID}/edit`,
							add_date: '2026-12-01T10:00:00Z',
						},
						{
							...AWARD_ENTRY,
							uid: '3f2b8c1e-0000-4000-8000-000000000002',
							title: 'Special Mention',
							event_date: null,
							year: 2025,
							edit_url: '/manage/film-impact/3f2b8c1e-0000-4000-8000-000000000002/edit',
							add_date: '2026-12-01T10:00:00Z',
						},
					],
				})
			)
		);

		render(<ManageFilmImpactPage />);

		const eventDateCell = (title) => {
			const row = screen.getByRole('link', { name: title }).closest('tr');
			const column = screen
				.getAllByRole('columnheader')
				.findIndex((header) => header.textContent === 'Event date');
			return within(row).getAllByRole('cell')[column];
		};

		await screen.findByRole('link', { name: 'Special Mention' });
		expect(eventDateCell('Special Mention')).toHaveTextContent(/^2025$/);
		expect(eventDateCell('Best Documentary')).toHaveTextContent(/^2026-05-29$/);
	});
});
