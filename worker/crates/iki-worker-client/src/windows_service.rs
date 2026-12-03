//! Service Control Manager registration for the Windows instrument worker.
#![allow(unsafe_code)]

use std::ffi::c_void;
use std::ptr::null;
use std::sync::atomic::{AtomicBool, AtomicPtr, Ordering};
use std::sync::{Mutex, OnceLock};

use windows_sys::Win32::System::Services::{
    RegisterServiceCtrlHandlerExW, SERVICE_ACCEPT_SHUTDOWN, SERVICE_ACCEPT_STOP,
    SERVICE_CONTROL_INTERROGATE, SERVICE_CONTROL_SHUTDOWN, SERVICE_CONTROL_STOP, SERVICE_RUNNING,
    SERVICE_STATUS, SERVICE_STATUS_HANDLE, SERVICE_STOP_PENDING, SERVICE_STOPPED,
    SERVICE_TABLE_ENTRYW, SERVICE_WIN32_OWN_PROCESS, SetServiceStatus, StartServiceCtrlDispatcherW,
};

const NAME: &str = "IkiWorker";
type Runner = Box<dyn FnOnce(&AtomicBool) -> Result<(), String> + Send>;
static RUNNER: OnceLock<Mutex<Option<Runner>>> = OnceLock::new();
static STOP: AtomicBool = AtomicBool::new(false);
static STATUS: AtomicPtr<c_void> = AtomicPtr::new(std::ptr::null_mut());

fn name() -> Vec<u16> {
    NAME.encode_utf16().chain([0]).collect()
}

fn status(handle: SERVICE_STATUS_HANDLE, state: u32, controls: u32, error: u32) {
    let info = SERVICE_STATUS {
        dwServiceType: SERVICE_WIN32_OWN_PROCESS,
        dwCurrentState: state,
        dwControlsAccepted: controls,
        dwWin32ExitCode: error,
        dwServiceSpecificExitCode: 0,
        dwCheckPoint: u32::from(state == SERVICE_STOP_PENDING),
        dwWaitHint: if state == SERVICE_STOP_PENDING {
            120_000
        } else {
            0
        },
    };
    // SAFETY: SCM owns the live handle. The status record is initialized for the call.
    unsafe { SetServiceStatus(handle, &raw const info) };
}

unsafe extern "system" fn control(
    control: u32,
    _event: u32,
    _event_data: *mut c_void,
    _context: *mut c_void,
) -> u32 {
    if matches!(control, SERVICE_CONTROL_STOP | SERVICE_CONTROL_SHUTDOWN) {
        STOP.store(true, Ordering::SeqCst);
        let handle = STATUS.load(Ordering::SeqCst);
        if !handle.is_null() {
            status(handle, SERVICE_STOP_PENDING, 0, 0);
        }
        0
    } else if control == SERVICE_CONTROL_INTERROGATE {
        0
    } else {
        120 // ERROR_CALL_NOT_IMPLEMENTED
    }
}

unsafe extern "system" fn main(_argc: u32, _argv: *mut *mut u16) {
    // SAFETY: the service name is NUL-terminated and the callback takes SC manager arguments.
    let handle = unsafe { RegisterServiceCtrlHandlerExW(name().as_ptr(), Some(control), null()) };
    if handle.is_null() {
        return;
    }
    STATUS.store(handle, Ordering::SeqCst);
    status(
        handle,
        SERVICE_RUNNING,
        SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN,
        0,
    );
    let runner = RUNNER.get().and_then(|slot| slot.lock().ok()?.take());
    let result = runner
        .ok_or_else(|| "Missing the worker service runner.".to_owned())
        .and_then(|run| run(&STOP));
    let code = match result {
        Ok(()) => 0,
        Err(error) => {
            eprintln!("IkiWorker: {error}");
            1064 // ERROR_EXCEPTION_IN_SERVICE
        }
    };
    status(handle, SERVICE_STOPPED, 0, code);
    STATUS.store(std::ptr::null_mut(), Ordering::SeqCst);
}

/// Run the approved worker under the Windows Service Control Manager.
/// # Errors
/// Returns an error if this is already registered or SCM cannot dispatch it.
pub fn dispatch(
    run: impl FnOnce(&AtomicBool) -> Result<(), String> + Send + 'static,
) -> Result<(), String> {
    if RUNNER.set(Mutex::new(Some(Box::new(run)))).is_err() {
        return Err("The worker service was already set up.".to_owned());
    }
    let mut name = name();
    let table = [
        SERVICE_TABLE_ENTRYW {
            lpServiceName: name.as_mut_ptr(),
            lpServiceProc: Some(main),
        },
        SERVICE_TABLE_ENTRYW::default(),
    ];
    // SAFETY: the table and name live until SCM comes back; the last entry is all zeros.
    if unsafe { StartServiceCtrlDispatcherW(table.as_ptr()) } == 0 {
        return Err(format!(
            "Couldn't start the Windows worker service: {}",
            std::io::Error::last_os_error()
        ));
    }
    Ok(())
}
