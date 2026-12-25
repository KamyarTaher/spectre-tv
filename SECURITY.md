# Security policy

Security fixes target the `main` branch. Please check the latest revision when reporting a problem.

## Report privately

Use [GitHub Private Vulnerability Reporting](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/report-privately). Open the repository's **Security** tab and choose **Report a vulnerability**. Include the affected revision, platform, relevant settings, impact and minimal steps using synthetic data. Remove credentials, personal details, local paths and library contents.

Keep vulnerability details out of public issues, pull requests and logs. If the private reporting button is unavailable, request that maintainers enable it without disclosing details.

## Threat model

Spectre TV serves one trusted household. The Python listeners default to loopback. Docker Compose publishes only the API port on host loopback, with a bridge listener inside the container. Every listener checks the Host header. A loopback listener accepts loopback names only, any other one also accepts bare IP addresses, which a website cannot take over. All other names must be listed in `SPECTRE_ALLOWED_HOSTS`. The state directory is created for the server's user alone.

Anyone who can reach the service can browse the library, play files and change shared history. With spectre-lt on they can also add torrents. The server checks the file, names it itself and keeps it in its state directory. It never opens an address given in the page. The trackers and web seeds that a torrent names are contacted by the spectre-lt daemon, with libtorrent's protection against requests to local services. Restrict access to trusted devices on a private LAN or through an authenticated proxy. Keep the service off the public internet. Source adapters, installed Spotlight code and the configured static directory are trusted. Review them before use.

Reports in scope include

- Requests that bypass loopback host checks or allow unwanted cross-origin actions.
- Reads outside the configured library, unsafe link handling or disclosure of keys, paths or state.
- Unexpected network access, command execution or excessive resource consumption during media processing.
- Script or markup injection through catalog data, worker messages or launcher input.

Use an isolated local instance and synthetic media when reproducing a problem.
