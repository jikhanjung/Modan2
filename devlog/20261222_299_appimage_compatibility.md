# AppImage 호환성: glibc와 Wayland

## 날짜
2026-12-22

## 배경

devlog 298의 자동 업데이트를 실제 릴리스로 시험하다가 AppImage가 시작하지 않는 경우를
두 가지 찾았다.

## 1. glibc

AppImage는 실행하는 시스템의 glibc를 쓴다. PyInstaller는 빌드한 시스템의 라이브러리
(libglib, libk5crypto 등)를 번들에 넣으므로, 번들이 요구하는 glibc는 빌드 시스템이 정한다.

| 릴리스 | 빌드한 `ubuntu-latest` | 필요한 glibc |
|---|---|---|
| 0.2.0 | 24.04 | 2.38 |
| 0.2.1, 0.2.2 | 26.04 | 2.43 |

`ubuntu-latest`가 26.04로 넘어가면서 조용히 깨졌다. 빌드 안의 스모크 테스트는 빌드한
바로 그 시스템에서 돌리므로 알 수 없었다. 매뉴얼은 "Ubuntu 20.04+"(설치)와
"18.04+"(FAQ)라고 서로 다르게 적고 있었고 둘 다 사실이 아니었다.

- **Ubuntu 22.04 컨테이너에서 빌드한다.** `ubuntu-22.04` 러너가 더 간단하지만, GitHub는 최신
  이미지 두 개만 지원하고 26.04가 나왔으니 22.04가 다음 차례다. 컨테이너는 그 영향을 받지
  않는다.
- 컨테이너에서 달라지는 점: 기본 셸이 `sh`, `sudo`·git·curl 없음, FUSE 없음
  (`APPIMAGE_EXTRACT_AND_RUN=1`), 러너의 도구 캐시를 공유해서 `setup-python`이 러너용
  Python을 집어 옴(`AGENT_TOOLSDIRECTORY`를 빈 폴더로 지정), 러너에는 있던 `libxkbcommon-x11-0`와 GL 라이브러리 없음.
- **`packaging/linux/check_glibc.sh`** 가 번들의 모든 바이너리를 검사해 2.35보다 새 glibc가
  필요하면 빌드를 실패시킨다. 이전 AppImage에 돌리면 둘 다 걸린다.
- 지원 범위는 Ubuntu 22.04+, Debian 12+, Fedora 36+(glibc 2.35 이상)로 고쳐 적었다.

## 2. Wayland

PyOpenGL은 `WAYLAND_DISPLAY`가 있으면 EGL을 고르는데, 그 모듈
(`OpenGL.platform.egl`)은 PyInstaller 훅이 넣지 않는다. Qt는 따로 정한다: GNOME이면 X11,
KDE 등이면 Wayland(Qt 5.15 `qguiapplication.cpp`). 뷰어가 쓰는 QGLWidget과 GLUT는 X11용이므로
EGL 모듈을 넣는 것은 답이 아니다.

`main.py`가 PyQt5와 OpenGL을 불러오기 전에 `QT_QPA_PLATFORM=xcb`와
`PYOPENGL_PLATFORM=glx`를 정한다(Linux이고 `DISPLAY`가 있을 때, 사용자가 이미 정했으면 그대로).
Wayland 데스크톱에서는 XWayland로 돌아간다.

## 빌드 검사

완성된 AppImage **파일**을 Wayland 비슷한 환경에서 실행해 본다. 전에는 AppImage로 묶기
전의 폴더만, X11 환경에서 시험했다.
