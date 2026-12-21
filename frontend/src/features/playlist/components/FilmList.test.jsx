import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import Sortable from 'sortablejs';
import { FilmList } from './FilmList';

const move = vi.fn();
const remove = vi.fn();

vi.mock('sortablejs', () => ({
	default: { create: vi.fn(() => ({ destroy: vi.fn() })) },
}));

vi.mock('../hooks/usePlaylistMediaMutations', () => ({
	useMovePlaylistMediaMutation: () => ({ move }),
	useRemovePlaylistMediaMutation: () => ({ mutate: remove }),
}));

const media = ['a', 'b', 'c'].map((token) => ({
	friendly_token: token,
	title: `Film ${token}`,
	url: `/view?m=${token}`,
	views: 1,
}));

function tokensOf(list) {
	return [...list.children].map((item) => item.dataset.mediaToken);
}

describe('FilmList drag reorder', () => {
	beforeEach(() => {
		vi.clearAllMocks();
	});

	it('reverts the SortableJS DOM move in onEnd so React stays the DOM owner', () => {
		render(<FilmList config={{}} isOwner media={media} onShare={() => {}} playlistToken="tok" />);

		const [list, options] = Sortable.create.mock.calls[0];
		expect(tokensOf(list)).toEqual(['a', 'b', 'c']);

		// Simulate SortableJS physically moving row 0 to the end on drop.
		const item = list.children[0];
		list.appendChild(item);
		expect(tokensOf(list)).toEqual(['b', 'c', 'a']);

		options.onEnd({ from: list, item, oldIndex: 0, newIndex: 2 });

		expect(tokensOf(list)).toEqual(['a', 'b', 'c']);
		expect(move).toHaveBeenCalledTimes(1);
		expect(move.mock.calls[0][1]).toBe(0);
		expect(move.mock.calls[0][2]).toBe(2);
	});

	it('ignores drops on the same position', () => {
		render(<FilmList config={{}} isOwner media={media} onShare={() => {}} playlistToken="tok" />);

		const [list, options] = Sortable.create.mock.calls[0];
		options.onEnd({ from: list, item: list.children[1], oldIndex: 1, newIndex: 1 });

		expect(move).not.toHaveBeenCalled();
	});
});

describe('FilmList with a film listed twice', () => {
	const screening = [
		{ playlist_media_id: 1, friendly_token: 'trailer', title: 'Trailer', url: '/view?m=trailer' },
		{ playlist_media_id: 2, friendly_token: 'film-a', title: 'Film A', url: '/view?m=film-a' },
		{ playlist_media_id: 3, friendly_token: 'film-b', title: 'Film B', url: '/view?m=film-b' },
		{ playlist_media_id: 4, friendly_token: 'trailer', title: 'Trailer', url: '/view?m=trailer' },
	];

	beforeEach(() => {
		vi.clearAllMocks();
	});

	it('removes the copy whose row menu was used', async () => {
		const user = userEvent.setup();
		render(<FilmList config={{}} isOwner media={screening} onShare={() => {}} playlistToken="tok" />);

		const lastRow = screen.getAllByRole('listitem')[3];
		await user.click(within(lastRow).getByRole('button', { name: 'More actions for Trailer' }));
		await user.click(within(lastRow).getByRole('button', { name: 'Remove from playlist' }));

		expect(remove).toHaveBeenCalledExactlyOnceWith({ entry: screening[3] });
	});

	it('shows the remaining copy in place after the first one is removed', () => {
		const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {});
		const { rerender } = render(
			<FilmList config={{}} isOwner media={screening} onShare={() => {}} playlistToken="tok" />
		);

		rerender(<FilmList config={{}} isOwner media={screening.slice(1)} onShare={() => {}} playlistToken="tok" />);
		const errors = consoleError.mock.calls.flat().join(' ');
		consoleError.mockRestore();

		const [list] = Sortable.create.mock.calls.at(-1);
		expect(tokensOf(list)).toEqual(['film-a', 'film-b', 'trailer']);
		expect(errors).not.toContain('same key');
	});
});
