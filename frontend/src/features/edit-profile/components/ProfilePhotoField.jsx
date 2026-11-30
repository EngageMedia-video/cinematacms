import { useEffect, useRef } from 'react';
import { Button } from '../../shared/components';

function formatMb(bytes) {
	return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function pickPhoto(file, maxBytes) {
	if (file.size > maxBytes) {
		return {
			file: null,
			preview: '',
			name: '',
			error: `${file.name} is ${formatMb(file.size)}. Choose an image up to 2 MB.`,
		};
	}
	return { file, preview: URL.createObjectURL?.(file) ?? '', name: file.name, error: '' };
}

export function ProfilePhotoField({ initial, currentUrl, maxBytes, photo, onChange }) {
	const inputRef = useRef(null);
	const preview = photo.preview || currentUrl;
	const status =
		photo.error ||
		(photo.name
			? `${photo.name} · saved when you update your profile`
			: preview
				? ''
				: 'No photo yet. Your initial shows instead.');

	useEffect(() => {
		if (!photo.preview) return undefined;
		return () => URL.revokeObjectURL?.(photo.preview);
	}, [photo.preview]);

	return (
		<div className="flex items-center gap-5">
			<span
				className="inline-flex h-24 w-24 shrink-0 items-center justify-center overflow-hidden rounded-full border border-border-subtle bg-bg-surface-muted"
				aria-hidden="true"
			>
				{preview ? (
					<img src={preview} alt="" className="block h-full w-full object-cover" />
				) : (
					<span className="text-[32px] leading-none font-medium text-text-muted">{initial}</span>
				)}
			</span>
			<div className="min-w-0">
				<span id="id_logo-label" className="body-body-16-regular block text-text-strong">
					Profile photo or logo
				</span>
				<span id="id_logo-helper" className="body-body-12-regular mt-1 block text-text-muted">
					Square JPG or PNG, up to 2 MB. It shows next to your name across Cinemata.
				</span>
				<div className="mt-3 flex flex-wrap items-center gap-3">
					<input
						ref={inputRef}
						id="id_logo"
						name="logo"
						type="file"
						accept="image/*"
						className="sr-only"
						aria-labelledby="id_logo-label"
						aria-describedby="id_logo-helper id_logo-status"
						onChange={(event) => {
							const file = event.target.files?.[0];
							if (file) onChange(pickPhoto(file, maxBytes));
						}}
					/>
					<Button variant="secondary" size="sm" type="button" onClick={() => inputRef.current?.click()}>
						Choose image
					</Button>
					<span
						id="id_logo-status"
						role="status"
						className={`body-body-12-regular min-w-0 wrap-anywhere ${photo.error ? 'text-text-danger' : 'text-text-muted'}`}
					>
						{status}
					</span>
				</div>
			</div>
		</div>
	);
}
