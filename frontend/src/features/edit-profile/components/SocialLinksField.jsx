import { Button, Icon } from '../../shared/components';
import { describeSocialLink } from '../socialLinks';

const BADGE_CLASSES = {
	ok: 'bg-bg-surface-muted text-text',
	empty: 'border border-dashed border-border-strong bg-transparent text-text-muted',
	bad: 'bg-bg-danger-subtle text-text-danger',
};

// The icon files are named social-<platform id>.svg, so "linkedin" becomes "socialLinkedin".
function iconFor(check) {
	return check.platform ? `social${check.platform.id[0].toUpperCase()}${check.platform.id.slice(1)}` : 'socialLink';
}

function hiddenCount(rows, checks) {
	return rows.filter((row, index) => row.legacy && checks[index].error).length;
}

export function SocialLinksField({ rows, checks, max, addRef, focusRowRef, onAdd, onBlur, onChange, onRemove }) {
	const hidden = hiddenCount(rows, checks);
	const atMax = rows.length >= max;

	return (
		<div role="group" aria-labelledby="sl-label" aria-describedby="sl-help">
			<span id="sl-label" className="body-body-16-regular mb-1 block text-text-strong">
				Social media links
			</span>
			<span id="sl-help" className="body-body-12-regular block text-text-muted">
				Up to {max} links. Instagram, Facebook, YouTube, Vimeo, TikTok, X, Threads, Bluesky and LinkedIn show as
				your @handle. Any other link shows its full address.
			</span>
			{hidden ? (
				<div
					role="status"
					className="body-body-14-regular mt-3 rounded-lg bg-bg-warning-subtle px-4 py-3 text-text-warning"
				>
					{hidden === 1 ? '1 saved link is' : `${hidden} saved links are`} hidden from your profile until you
					fix it. Change or remove it before you update your profile.
				</div>
			) : null}
			<ul className="m-0 mt-4 flex list-none flex-col gap-4 p-0">
				{rows.map((row, index) => {
					const check = checks[index];
					const showError = Boolean(check.error) && (row.touched || row.legacy);
					const message = showError
						? `${row.legacy ? 'Hidden from your profile. ' : ''}${check.error}`
						: !check.error && !check.empty
							? describeSocialLink(check)
							: '';
					const state = showError ? 'bad' : check.empty ? 'empty' : 'ok';
					const inputId = `sl-in-${row.id}`;
					const messageId = `sl-msg-${row.id}`;
					return (
						<li key={row.id} className="flex items-start gap-3">
							<span
								aria-hidden="true"
								className={`-mt-1.5 inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-full ${BADGE_CLASSES[state]}`}
							>
								<Icon name={iconFor(check)} size={18} decorative />
							</span>
							<div className="min-w-0 flex-1">
								<div className="flex items-center gap-3">
									<input
										ref={(element) => {
											if (element && focusRowRef.current === row.id) {
												focusRowRef.current = null;
												element.focus();
											}
										}}
										id={inputId}
										type="url"
										name="social_media_links"
										inputMode="url"
										placeholder="https://instagram.com/your-name"
										value={row.url}
										aria-label={`Social media link ${index + 1}`}
										aria-describedby={messageId}
										aria-invalid={showError || undefined}
										className="field-input body-body-16-regular block w-full min-w-0 flex-1 appearance-none border-none bg-transparent p-0 text-text-strong outline-none placeholder:text-text-muted focus:outline-none focus:ring-0 focus-visible:outline-none"
										onChange={(event) => onChange(row.id, event.target.value)}
										onBlur={() => onBlur(row.id)}
									/>
									<button
										type="button"
										title="Remove"
										aria-label={`Remove social media link ${index + 1}`}
										className="inline-flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-[4px] border-0 bg-transparent p-0 text-text-muted transition-[transform,color,background-color] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] hover:bg-bg-danger-subtle hover:text-text-danger focus-visible:bg-bg-danger-subtle focus-visible:text-text-danger focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring-focus active:scale-[0.97] motion-reduce:transition-none motion-reduce:active:scale-100"
										onClick={() => onRemove(row.id)}
									>
										<Icon name="close" size={18} decorative />
									</button>
								</div>
								<div
									className={`mt-3 border-b ${showError ? 'border-border-danger' : check.empty ? 'border-border-strong' : 'border-border-active'}`}
								/>
								<span
									id={messageId}
									className={`body-body-12-regular mt-2 block ${showError ? 'text-text-danger' : 'text-text-muted'}`}
								>
									{message}
								</span>
							</div>
						</li>
					);
				})}
			</ul>
			<div className="mt-4 flex flex-wrap items-center gap-3">
				<Button ref={addRef} variant="primary-outline" size="sm" type="button" disabled={atMax} onClick={onAdd}>
					+ Add link
				</Button>
				{atMax ? (
					<span className="body-body-12-regular text-text-muted">
						You’ve added {max} links, the most a profile shows.
					</span>
				) : null}
			</div>
		</div>
	);
}
