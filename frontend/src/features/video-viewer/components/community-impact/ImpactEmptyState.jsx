import PropTypes from 'prop-types';
import { Button } from '../../../shared/components';
import heartIcon from './assets/impact-heart.svg';

const EMPTY_ACTION_CLASSES =
	'h-10 bg-bg-secondary px-4 py-0 text-text-on-primary hover:bg-bg-secondary-hover focus-visible:ring-2 focus-visible:ring-ring-focus';

// The Figma "Impact Group" card around a film with no impact listed yet.
export function ImpactEmptyState({ canAdd = true, onAddImpact }) {
	return (
		<div className="box-border flex min-h-[360px] w-full flex-col rounded-ds-8 border border-solid border-border p-4">
			<div className="flex flex-1 flex-col items-center justify-center gap-8 p-6 text-center">
				<img src={heartIcon} alt="" aria-hidden="true" width={58} height={54} className="shrink-0" />
				<div className="flex flex-col items-center gap-6">
					<div className="flex flex-col items-center gap-5">
						<h3 className="heading-h4-32-medium m-0 text-text-strong">
							Where has this film made an impact?
						</h3>
						<p className="body-body-14-regular m-0 text-text-muted">
							Share recognition, screenings, teaching or research, references in other works, or articles
							and reviews so the community can see how this film travels.
						</p>
					</div>
					{canAdd ? (
						<Button className={EMPTY_ACTION_CLASSES} onClick={onAddImpact}>
							ADD IMPACT
						</Button>
					) : null}
				</div>
			</div>
		</div>
	);
}

ImpactEmptyState.propTypes = {
	canAdd: PropTypes.bool,
	onAddImpact: PropTypes.func,
};

// The body of the PLAYLISTS card while no playlist holds the film.
export function PlaylistsEmptyState({ onAddToPlaylist }) {
	return (
		<div className="flex flex-1 flex-col items-center justify-center gap-6 p-6 text-center">
			<div className="flex flex-col items-center gap-5">
				<h4 className="heading-h6-20-bold m-0 text-text-strong">Not in Playlist</h4>
				<p className="body-body-14-regular m-0 text-text-muted">Add this video to a playlist</p>
			</div>
			{onAddToPlaylist ? (
				<Button className={EMPTY_ACTION_CLASSES} onClick={onAddToPlaylist}>
					ADD TO PLAYLIST
				</Button>
			) : null}
		</div>
	);
}

PlaylistsEmptyState.propTypes = {
	onAddToPlaylist: PropTypes.func,
};
