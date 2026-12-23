use std::net::{IpAddr, UdpSocket};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::Value;

pub const DISCOVERY_UDP_PORT: u16 = 41890;
const DISCOVER_PACKET: &[u8] = b"DELUGI_DISCOVER";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DiscoveredServer {
    pub url: String,
    pub ip: String,
    pub port: u16,
    pub name: String,
    pub version: String,
}

/// Разбирает JSON-ответ UDP-ответчика сервера TRMNL.
pub fn parse_discovery_reply(src_ip: IpAddr, payload: &[u8]) -> Option<DiscoveredServer> {
    let val: Value = serde_json::from_slice(payload).ok()?;
    if val.get("service").and_then(|v| v.as_str()) != Some("trmnl") {
        return None;
    }
    let port = val.get("port").and_then(|v| v.as_u64()).unwrap_or(8090) as u16;
    let name = val
        .get("name")
        .and_then(|v| v.as_str())
        .unwrap_or("Делюги • TRMNL")
        .to_string();
    let version = val
        .get("version")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let ip = src_ip.to_string();
    Some(DiscoveredServer {
        url: format!("http://{ip}:{port}"),
        ip,
        port,
        name,
        version,
    })
}

/// Ищет локальный сервер TRMNL по UDP broadcast (порт 41890) в Wi-Fi / на этом ПК.
pub fn discover_server() -> Option<DiscoveredServer> {
    let socket = UdpSocket::bind("0.0.0.0:0").ok()?;
    let _ = socket.set_broadcast(true);
    let _ = socket.set_read_timeout(Some(Duration::from_millis(350)));

    // На ПК проверяем localhost + общий broadcast; на Android — broadcast в Wi-Fi
    #[cfg(not(target_os = "android"))]
    let _ = socket.send_to(DISCOVER_PACKET, ("127.0.0.1", DISCOVERY_UDP_PORT));
    let _ = socket.send_to(DISCOVER_PACKET, ("255.255.255.255", DISCOVERY_UDP_PORT));

    let deadline = Instant::now() + Duration::from_millis(1200);
    let mut buf = [0u8; 512];
    let mut found: Vec<DiscoveredServer> = Vec::new();

    while Instant::now() < deadline {
        match socket.recv_from(&mut buf) {
            Ok((len, src)) => {
                if let Some(srv) = parse_discovery_reply(src.ip(), &buf[..len]) {
                    if !found.iter().any(|x| x.url == srv.url) {
                        found.push(srv);
                    }
                    // На ПК достаточно первого ответа от 127.0.0.1
                    #[cfg(not(target_os = "android"))]
                    if src.ip().is_loopback() {
                        break;
                    }
                }
            }
            Err(ref e)
                if e.kind() == std::io::ErrorKind::WouldBlock
                    || e.kind() == std::io::ErrorKind::TimedOut =>
            {
                if !found.is_empty() {
                    break;
                }
            }
            Err(_) => break,
        }
    }

    if found.is_empty() {
        return None;
    }

    // Предпочитаем loopback на ПК и LAN IP на Android
    #[cfg(not(target_os = "android"))]
    if let Some(local) = found.iter().find(|s| s.ip == "127.0.0.1") {
        return Some(local.clone());
    }
    if let Some(lan) = found.iter().find(|s| s.ip.starts_with("192.168.")) {
        return Some(lan.clone());
    }
    found.into_iter().next()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::Ipv4Addr;

    #[test]
    fn parse_valid_discovery_json() {
        let raw = br#"{"service":"trmnl","name":"TRMNL","port":8090,"version":"1.3.2"}"#;
        let ip = IpAddr::V4(Ipv4Addr::new(192, 168, 100, 64));
        let srv = parse_discovery_reply(ip, raw).unwrap();
        assert_eq!(srv.url, "http://192.168.100.64:8090");
        assert_eq!(srv.port, 8090);
        assert_eq!(srv.version, "1.3.2");
    }

    #[test]
    fn ignore_foreign_udp_reply() {
        let raw = br#"{"service":"other","port":1234}"#;
        let ip = IpAddr::V4(Ipv4Addr::new(192, 168, 1, 2));
        assert!(parse_discovery_reply(ip, raw).is_none());
    }
}
