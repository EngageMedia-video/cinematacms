import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { getExistingVideoPlayer } from '../../comments/utils/videoPlayer';
import { CommunityImpactSection } from './CommunityImpactSection';

vi.mock('../../comments/utils/videoPlayer', () => ({
	getExistingVideoPlayer: vi.fn(() => null),
}));

const contributorEntry = {
	viewer_sees_status: true,
	viewer_can_delete: true,
	viewer_can_edit: false,
	viewer_review_url: '',
};

function screening(uid, title, year) {
	return { uid, category: 'screening', title, organiser: `${title} Club`, year, author_name: 'Another Member' };
}

const entries = {
	award: [
		{
			...contributorEntry,
			uid: 'w1',
			category: 'award',
			title: 'Best Editing',
			organiser: 'SEA Independent Film Awards',
			year: 2026,
			status: 'approved',
			author_name: 'Dewi Lestari',
		},
		{
			...contributorEntry,
			uid: 'w2',
			category: 'award',
			title: 'Honorable Mention',
			award_result: 'special_mention',
			organiser: 'ABC Independent Film Awards',
			year: 2025,
			status: 'waiting_approval',
			author_name: 'Dewi Lestari',
			viewer_can_edit: true,
		},
	],
	screening: [
		screening('s1', 'Manila Community Film Night', 2021),
		screening('s2', 'Kuala Lumpur Community Film Night', 2022),
		screening('s3', 'Bali Community Film Night', 2020),
		screening('s4', 'Hanoi Doc Week', 2019),
	],
	teaching: [
		{
			uid: 't1',
			category: 'teaching',
			title: 'MEDIA 214: Climate Stories of Southeast Asia',
			organiser: 'Universitas Nusantara Raya',
			country_label: 'Indonesia',
			year: 2021,
			author_name: 'Another Member',
			status: 'waiting_approval',
			viewer_sees_status: true,
			viewer_review_url: '/manage/film-impact/t1/review',
		},
	],
	academic: [
		{
			uid: 'a1',
			category: 'academic',
			title: 'Legacy media course',
			event_date: '2019-03-01',
			viewer_sees_status: false,
			viewer_can_edit: true,
		},
	],
	curated: [{ uid: 'c1', title: 'Climate Justice Watchlist', event_date: '2025-06-10' }],
	saves: {
		lastEventAt: '2026-05-28T08:00:00Z',
		totalCount: { saves: 181, playlists: 11 },
		playlists: ['One', 'Two', 'Three', 'Four'].map((name) => ({
			friendly_token: `p-${name}`,
			title: `Playlist ${name}`,
			url: `/playlists/p-${name}`,
			add_date: '2026-01-01T00:00:00Z',
			curator_name: `Curator ${name}`,
		})),
	},
};

function group(name) {
	return screen.getByRole('region', { name });
}

describe('CommunityImpactSection', () => {
	it('lists the impact groups beside the playlists column', () => {
		render(<CommunityImpactSection entries={entries} />);

		expect(screen.getByRole('heading', { name: "Film's Impact" })).toBeInTheDocument();
		expect(
			screen.getByText(
				'For filmmakers & viewers. A list of where the film has been screened, written about, taught, or recognised'
			)
		).toBeVisible();
		expect(screen.getAllByRole('heading', { level: 3 }).map((heading) => heading.textContent)).toEqual([
			'Recognition',
			'Screened at',
			'Used in a course / class',
			'Playlists',
		]);
		expect(within(group('Recognition')).getByText('2')).toBeVisible();
		expect(within(group('Used in a course / class')).getByText('2')).toBeVisible();
		expect(within(group('Playlists')).getByText('11')).toBeVisible();
		expect(screen.queryByText('Climate Justice Watchlist')).not.toBeInTheDocument();
		expect(screen.queryByText('Where has this film made an impact?')).not.toBeInTheDocument();
	});

	it('shows each entry with its category details, year, and contributor', () => {
		render(<CommunityImpactSection entries={entries} />);

		const award = screen.getByRole('article', { name: 'Best Editing' });
		expect(within(award).getByText('SEA Independent Film Awards')).toBeVisible();
		expect(within(award).getByText('2026')).toBeVisible();
		expect(within(award).getByText('Dewi Lestari')).toBeVisible();
		expect(award).toHaveTextContent('Added by Dewi Lestari');

		expect(
			within(screen.getByRole('article', { name: 'Kuala Lumpur Community Film Night' })).getByText(
				'Organised by Kuala Lumpur Community Film Night Club'
			)
		).toBeVisible();
		expect(
			within(screen.getByRole('article', { name: 'MEDIA 214: Climate Stories of Southeast Asia' })).getByText(
				'Universitas Nusantara Raya, Indonesia'
			)
		).toBeVisible();
		expect(within(screen.getByRole('article', { name: 'Legacy media course' })).getByText('2019')).toBeVisible();
	});

	it('shows status badges only to viewers who may see them', () => {
		render(<CommunityImpactSection entries={entries} />);

		expect(within(screen.getByRole('article', { name: 'Best Editing' })).getByText('APPROVED')).toBeVisible();
		expect(
			within(screen.getByRole('article', { name: 'Honorable Mention' })).getByText('WAITING FOR REVIEW')
		).toBeVisible();
		expect(
			within(screen.getByRole('article', { name: 'Manila Community Film Night' })).queryByText(/APPROVED|WAITING/)
		).not.toBeInTheDocument();
	});

	it('previews three entries in a group and lists them all in the VIEW ALL dialog', async () => {
		const user = userEvent.setup();

		render(<CommunityImpactSection entries={entries} />);

		const screenings = group('Screened at');
		expect(
			within(screenings)
				.getAllByRole('article')
				.map((entry) => entry.getAttribute('aria-label'))
		).toEqual(['Kuala Lumpur Community Film Night', 'Manila Community Film Night', 'Bali Community Film Night']);
		expect(within(group('Recognition')).queryByRole('button', { name: /^View all/ })).not.toBeInTheDocument();

		const viewAll = within(screenings).getByRole('button', { name: 'View all: Screened at' });
		expect(viewAll).toHaveTextContent('VIEW ALL');
		expect(viewAll).toHaveAttribute('aria-haspopup', 'dialog');
		await user.click(viewAll);

		const dialog = screen.getByRole('dialog', { name: 'Screened at' });
		expect(within(dialog).getByRole('heading', { level: 2, name: 'Screened at' })).toBeVisible();
		expect(within(dialog).getByText('4')).toBeVisible();
		expect(
			within(dialog)
				.getAllByRole('article')
				.map((entry) => entry.getAttribute('aria-label'))
		).toEqual([
			'Kuala Lumpur Community Film Night',
			'Manila Community Film Night',
			'Bali Community Film Night',
			'Hanoi Doc Week',
		]);

		await user.keyboard('{Escape}');
		expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
		expect(viewAll).toHaveFocus();
	});

	it('moves to the delete confirmation from the VIEW ALL dialog', async () => {
		const user = userEvent.setup();
		const onDeleteImpact = vi.fn();
		const hanoi = { ...entries.screening[3], viewer_can_delete: true };

		render(
			<CommunityImpactSection
				entries={{ screening: [...entries.screening.slice(0, 3), hanoi] }}
				onDeleteImpact={onDeleteImpact}
			/>
		);

		await user.click(screen.getByRole('button', { name: 'View all: Screened at' }));
		await user.click(
			within(screen.getByRole('dialog', { name: 'Screened at' })).getByRole('button', {
				name: 'Delete Hanoi Doc Week',
			})
		);

		// One dialog at a time: the list closes and the confirmation takes its place.
		expect(screen.queryByRole('dialog', { name: 'Screened at' })).not.toBeInTheDocument();
		expect(screen.getByRole('heading', { name: 'Delete this impact?' })).toBeVisible();
		await user.click(screen.getByRole('button', { name: 'DELETE' }));

		expect(onDeleteImpact).toHaveBeenCalledWith(expect.objectContaining({ uid: 's4' }));
	});

	it('offers only the actions the viewer is allowed', () => {
		render(<CommunityImpactSection entries={entries} onDeleteImpact={vi.fn()} onEditImpact={vi.fn()} />);

		const approved = screen.getByRole('article', { name: 'Best Editing' });
		expect(within(approved).queryByRole('button', { name: 'Edit Best Editing' })).not.toBeInTheDocument();
		expect(within(approved).getByRole('button', { name: 'Delete Best Editing' })).toBeVisible();

		const waiting = screen.getByRole('article', { name: 'Honorable Mention' });
		expect(within(waiting).getByRole('button', { name: 'Edit Honorable Mention' })).toBeVisible();

		expect(
			within(screen.getByRole('article', { name: 'MEDIA 214: Climate Stories of Southeast Asia' })).getByRole(
				'link',
				{ name: 'Review MEDIA 214: Climate Stories of Southeast Asia' }
			)
		).toHaveAttribute('href', '/manage/film-impact/t1/review?from=film');

		// The form cannot edit legacy categories.
		expect(
			within(screen.getByRole('article', { name: 'Legacy media course' })).queryByRole('button', { name: /Edit/ })
		).not.toBeInTheDocument();
		expect(
			within(screen.getByRole('article', { name: 'Manila Community Film Night' })).queryByRole('button')
		).not.toBeInTheDocument();
	});

	it('edits an entry in the filled-in impact form', async () => {
		const user = userEvent.setup();
		const onEditImpact = vi.fn();

		render(<CommunityImpactSection entries={entries} onEditImpact={onEditImpact} />);

		await user.click(screen.getByRole('button', { name: 'Edit Honorable Mention' }));

		const dialog = screen.getByRole('dialog', { name: 'Edit community impact' });
		expect(within(dialog).getByRole('heading', { name: 'Edit this impact' })).toBeVisible();
		expect(within(dialog).getByRole('radio', { name: /^Recognition/ })).toBeChecked();
		expect(within(dialog).getByRole('radio', { name: /^Screening/ })).toBeDisabled();
		expect(within(dialog).getByLabelText('Given by')).toHaveValue('ABC Independent Film Awards');

		await user.clear(within(dialog).getByLabelText('Year'));
		await user.type(within(dialog).getByLabelText('Year'), '2024');
		await user.click(within(dialog).getByRole('button', { name: 'SAVE CHANGES' }));

		expect(onEditImpact).toHaveBeenCalledWith(entries.award[1], {
			category: 'award',
			title: 'Honorable Mention',
			organiser: 'ABC Independent Film Awards',
			year: 2024,
			details: '',
			url: '',
		});
	});

	it('deletes an entry only after it is confirmed', async () => {
		const user = userEvent.setup();
		const onDeleteImpact = vi.fn();

		render(<CommunityImpactSection entries={entries} onDeleteImpact={onDeleteImpact} />);

		await user.click(screen.getByRole('button', { name: 'Delete Best Editing' }));
		await user.click(screen.getByRole('button', { name: 'CANCEL' }));
		expect(onDeleteImpact).not.toHaveBeenCalled();

		await user.click(screen.getByRole('button', { name: 'Delete Best Editing' }));
		expect(screen.getByRole('heading', { name: 'Delete this impact?' })).toBeVisible();
		await user.click(screen.getByRole('button', { name: 'DELETE' }));

		expect(onDeleteImpact).toHaveBeenCalledWith(entries.award[0]);
		expect(screen.queryByRole('heading', { name: 'Delete this impact?' })).not.toBeInTheDocument();
	});

	describe('thanking a contributor', () => {
		const thankable = {
			uid: 'r1',
			category: 'referenced',
			title: 'Rivers Remember',
			status: 'approved',
			author_name: 'Dewi Lestari',
			viewer_can_edit: true,
			viewer_can_delete: true,
			viewer_can_thank: true,
		};

		it('lets the film owner say thanks with one action, below EDIT and DELETE', async () => {
			const user = userEvent.setup();
			const onThankImpact = vi.fn();

			render(
				<CommunityImpactSection
					entries={{ referenced: [thankable] }}
					onDeleteImpact={vi.fn()}
					onEditImpact={vi.fn()}
					onThankImpact={onThankImpact}
				/>
			);

			const entry = within(screen.getByRole('article', { name: 'Rivers Remember' }));
			expect(entry.getAllByRole('button').map((button) => button.textContent)).toEqual([
				'EDIT',
				'DELETE',
				'SAY THANKS',
			]);

			await user.click(entry.getByRole('button', { name: 'Say thanks to Dewi Lestari for Rivers Remember' }));

			expect(onThankImpact).toHaveBeenCalledWith(thankable);
			expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
		});

		it('offers no thanks once they were sent or when the viewer cannot thank', () => {
			render(
				<CommunityImpactSection
					entries={{
						referenced: [
							{ ...thankable, viewer_can_thank: false, viewer_has_thanked: true },
							{ ...thankable, uid: 'r2', title: 'Rivers Return', viewer_can_thank: false },
						],
					}}
					onThankImpact={vi.fn()}
				/>
			);

			expect(screen.queryByRole('button', { name: /^Say thanks/ })).not.toBeInTheDocument();
		});
	});

	it('lists the playlists that hold the film', async () => {
		const user = userEvent.setup();

		render(<CommunityImpactSection entries={entries} />);

		const playlists = group('Playlists');
		expect(
			within(playlists)
				.getAllByRole('link')
				.map((link) => link.getAttribute('href'))
		).toEqual(['/playlists/p-One', '/playlists/p-Two', '/playlists/p-Three']);
		expect(within(playlists).getByText('Curator One')).toBeVisible();

		await user.click(within(playlists).getByRole('button', { name: 'View all: Playlists' }));

		const dialog = screen.getByRole('dialog', { name: 'Playlists' });
		expect(
			within(dialog)
				.getAllByRole('link')
				.map((link) => link.getAttribute('href'))
		).toEqual(['/playlists/p-One', '/playlists/p-Two', '/playlists/p-Three', '/playlists/p-Four']);
	});

	it.each(['Screened at', 'Playlists'])('closes the VIEW ALL %s dialog with its close button', async (title) => {
		const user = userEvent.setup();

		render(<CommunityImpactSection entries={entries} />);

		const viewAll = within(group(title)).getByRole('button', { name: `View all: ${title}` });
		await user.click(viewAll);
		await user.click(within(screen.getByRole('dialog', { name: title })).getByRole('button', { name: 'Close' }));

		expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
		expect(viewAll).toHaveFocus();
	});

	it('shows both empty states side by side when nothing is listed', () => {
		render(<CommunityImpactSection entries={{}} />);

		expect(screen.getByText('Where has this film made an impact?')).toBeVisible();
		expect(within(group('Playlists')).getByText('0')).toBeVisible();
		expect(within(group('Playlists')).getByText('Not in Playlist')).toBeVisible();
		// The header and the empty impacts card each offer ADD IMPACT, as in the design.
		expect(screen.getAllByRole('button', { name: 'ADD IMPACT' })).toHaveLength(2);
	});

	it('keeps the empty PLAYLISTS card beside listed impacts', () => {
		render(<CommunityImpactSection entries={{ ...entries, saves: undefined }} />);

		expect(group('Recognition')).toBeVisible();
		expect(within(group('Playlists')).getByText('Not in Playlist')).toBeVisible();
		expect(screen.queryByText('Where has this film made an impact?')).not.toBeInTheDocument();
		expect(screen.getAllByRole('button', { name: 'ADD IMPACT' })).toHaveLength(1);
	});

	it('shows the impacts empty state beside listed playlists', () => {
		render(<CommunityImpactSection entries={{ saves: entries.saves }} />);

		expect(screen.getByText('Where has this film made an impact?')).toBeVisible();
		expect(within(group('Playlists')).getAllByRole('link')).toHaveLength(3);
		expect(screen.queryByText('Not in Playlist')).not.toBeInTheDocument();
	});

	it('offers ADD TO PLAYLIST on the empty PLAYLISTS card only with a handler', async () => {
		const user = userEvent.setup();
		const onAddToPlaylist = vi.fn();
		const { rerender } = render(<CommunityImpactSection entries={{}} onAddToPlaylist={onAddToPlaylist} />);

		await user.click(screen.getByRole('button', { name: 'ADD TO PLAYLIST' }));

		expect(onAddToPlaylist).toHaveBeenCalledTimes(1);

		rerender(<CommunityImpactSection entries={{}} />);

		expect(screen.queryByRole('button', { name: 'ADD TO PLAYLIST' })).not.toBeInTheDocument();
	});

	it('hides every ADD IMPACT button when adding is not allowed', () => {
		const { rerender } = render(<CommunityImpactSection canAdd={false} entries={{}} />);

		expect(screen.queryByRole('button', { name: 'ADD IMPACT' })).not.toBeInTheDocument();

		rerender(<CommunityImpactSection canAdd={false} entries={entries} />);

		expect(screen.queryByRole('button', { name: 'ADD IMPACT' })).not.toBeInTheDocument();
	});

	it('opens the add dialog and forwards submitted values', async () => {
		const user = userEvent.setup();
		const onAddImpact = vi.fn();

		render(<CommunityImpactSection entries={{}} onAddImpact={onAddImpact} />);

		await user.click(screen.getAllByRole('button', { name: 'ADD IMPACT' })[0]);
		await user.click(screen.getByRole('radio', { name: /^Article or Review/ }));
		await user.type(screen.getByLabelText('Title'), 'Films that changed the conversation');
		await user.type(screen.getByLabelText('Year'), '2023');
		await user.type(screen.getByLabelText('Created by'), 'Dewi Lestari');
		await user.click(screen.getByRole('button', { name: 'ADD IMPACT' }));

		expect(onAddImpact).toHaveBeenCalledWith({
			category: 'article',
			title: 'Films that changed the conversation',
			year: 2023,
			creator: 'Dewi Lestari',
			publication: '',
			details: '',
			url: '',
		});
	});

	it('clears a submit error when the add dialog is cancelled', async () => {
		const user = userEvent.setup();
		const onSubmitErrorClear = vi.fn();

		render(
			<CommunityImpactSection
				entries={{}}
				onSubmitErrorClear={onSubmitErrorClear}
				submitStatus="error"
				submitError={{ field: 'year', message: 'Enter a year between 1900 and 2026.' }}
			/>
		);

		await user.click(screen.getAllByRole('button', { name: 'ADD IMPACT' })[0]);
		await user.click(screen.getByRole('button', { name: 'CANCEL' }));

		expect(onSubmitErrorClear).toHaveBeenCalledTimes(1);
	});

	it('forwards submit errors into the add dialog', async () => {
		const user = userEvent.setup();

		render(
			<CommunityImpactSection
				entries={{}}
				submitStatus="error"
				submitError={{
					field: 'url',
					message: 'Link is not trustworthy. Please use a secure HTTPS link.',
				}}
			/>
		);

		await user.click(screen.getAllByRole('button', { name: 'ADD IMPACT' })[0]);

		expect(screen.getByText('Link is not trustworthy. Please use a secure HTTPS link.')).toBeVisible();
	});

	// A film that ends while a dialog is open would autoplay the next film and lose the dialog.
	describe('while a dialog is open', () => {
		function playingFilm() {
			const player = { paused: vi.fn(() => false), pause: vi.fn(), play: vi.fn(() => Promise.resolve()) };
			getExistingVideoPlayer.mockReturnValue(player);
			return player;
		}

		afterEach(() => {
			getExistingVideoPlayer.mockReset();
			getExistingVideoPlayer.mockReturnValue(null);
		});

		it('pauses the film while the add dialog is open and plays it again on close', async () => {
			const user = userEvent.setup();
			const player = playingFilm();

			render(<CommunityImpactSection entries={{}} />);

			expect(player.pause).not.toHaveBeenCalled();
			await user.click(screen.getAllByRole('button', { name: 'ADD IMPACT' })[0]);
			expect(player.pause).toHaveBeenCalledTimes(1);
			expect(player.play).not.toHaveBeenCalled();

			await user.click(screen.getByRole('button', { name: 'CANCEL' }));
			expect(player.play).toHaveBeenCalledTimes(1);
		});

		it('pauses the film while the VIEW ALL playlists dialog is open', async () => {
			const user = userEvent.setup();
			const player = playingFilm();

			render(<CommunityImpactSection entries={entries} />);

			await user.click(within(group('Playlists')).getByRole('button', { name: 'View all: Playlists' }));
			expect(screen.getByRole('dialog', { name: 'Playlists' })).toBeVisible();
			expect(player.pause).toHaveBeenCalledTimes(1);
			expect(player.play).not.toHaveBeenCalled();

			await user.keyboard('{Escape}');
			expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
			expect(player.play).toHaveBeenCalledTimes(1);
		});

		it('keeps the film paused when VIEW ALL hands over to the delete confirmation', async () => {
			const user = userEvent.setup();
			const player = playingFilm();
			const hanoi = { ...entries.screening[3], viewer_can_delete: true };

			render(
				<CommunityImpactSection
					entries={{ screening: [...entries.screening.slice(0, 3), hanoi] }}
					onDeleteImpact={vi.fn()}
				/>
			);

			await user.click(screen.getByRole('button', { name: 'View all: Screened at' }));
			await user.click(
				within(screen.getByRole('dialog', { name: 'Screened at' })).getByRole('button', {
					name: 'Delete Hanoi Doc Week',
				})
			);
			expect(screen.getByRole('heading', { name: 'Delete this impact?' })).toBeVisible();
			expect(player.pause).toHaveBeenCalledTimes(1);
			expect(player.play).not.toHaveBeenCalled();

			await user.click(screen.getByRole('button', { name: 'CANCEL' }));
			expect(player.play).toHaveBeenCalledTimes(1);
		});
	});
});
