# Mini App: before and after

The original interface and the React / Material 3 redesign, shown in English and dark mode. New screenshots use isolated sample data, not real accounts or downloads. They show actual components from the production build, not mockups.

## Download preview

The same title, creator, duration and estimated size make the layout change easier to compare. Preview metadata is an offline fixture, not a fresh download or availability check.

| Before | After |
| --- | --- |
| ![Original download preview](07-preview.png) | ![Material 3 download preview](compare-07-preview-new-en.png) |

## Statistics

The same totals and source distribution: 148 downloads, 131 succeeded, 17 failed. Chat names in the new image are fictional. Statistics now live inside administrator settings instead of a primary destination.

| Before | After |
| --- | --- |
| ![Original statistics](03-stats.png) | ![Material 3 statistics](compare-03-stats-new-en.png) |

## Settings

Settings are now grouped into expandable sections. These separate captures correspond to the appearance, cache and engine controls visible in the original screen; they are not one continuous screenshot.

<table>
<tr><th width="50%">Before</th><th width="50%">After</th></tr>
<tr>
<td valign="top"><img src="04-settings.png" alt="Original settings" width="100%"></td>
<td valign="top">
<img src="compare-04-settings-new-en.png" alt="Appearance and interface language" width="100%">
<img src="compare-04-cache-new-en.png" alt="Cache settings: 26 entries, limit 1000, seven days" width="100%">
<img src="compare-04-engines-new-en.png" alt="Engine controls" width="100%">
</td>
</tr>
</table>

## Download history

Four completed Instagram/TikTok entries in both views. The new history API does not provide thumbnails, file sizes or Telegram message links, so the new interface does not fabricate them. Retry is available for failed jobs; completed jobs are not shown with the old universal “Again” button.

| Before | After |
| --- | --- |
| ![Original history](05-history.png) | ![Material 3 history](compare-05-history-new-en.png) |

## Cookies

The same approximate 90-day refresh interval and three-day warning setting. The new interface distinguishes a planned refresh date from verified authentication: “present” does not mean the session was checked online. The Save action belongs to the enclosing settings form and is outside this section crop.

| Before | After |
| --- | --- |
| ![Original cookies panel](06-cookies.png) | ![Material 3 cookies panel](compare-06-cookies-new-en.png) |

## Download progress

Both examples show a YouTube download at 65%. The new component shows a proportional Material progress bar; this comparison does not imply it exposes the old speed/ETA text.

| Before | After |
| --- | --- |
| ![Original progress](02-progress.png) | ![Material 3 progress](compare-02-progress-new-en.png) |

## Full interface

For the surrounding navigation and complete screens, see [light home](miniapp-home-light-en.png), [dark home](miniapp-home-dark-en.png), [history](miniapp-history-light-en.png), [settings](miniapp-settings-light-en.png) and [desktop](miniapp-desktop-dark-en.png).

## Capture notes

- Original `01-group.png` and `08-notify.png` show Telegram messages, not the Mini App. No fake “redesigned” Telegram screenshots were created.
- Original files remain unchanged. They contain historical data and manual redactions; review those redactions before publishing them somewhere new.
- New captures use a 520px browser viewport and 2× pixel density. Each complete section has its original horizontal page margins and 24px of extra space above and below. Viewport height expands to fit the section. Unrelated content and fixed navigation are hidden only during capture, without changing component layout, text or data.
- Different image heights reflect the actual layouts. These are feature comparisons, not pixel-identical measurements or full feature-parity claims.
- Reproduce from the project root:

```sh
npm run build
node tests/screenshots-miniapp.cjs --comparison
```

The capture script uses installed Edge by default. Override `PLAYWRIGHT_CHANNEL` if needed. It intercepts network requests with local fixtures and never uses production credentials.
