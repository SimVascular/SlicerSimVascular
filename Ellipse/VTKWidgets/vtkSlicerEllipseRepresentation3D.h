/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#ifndef __vtkSlicerEllipseRepresentation3D_h
#define __vtkSlicerEllipseRepresentation3D_h

#include "vtkSlicerEllipseModuleVTKWidgetsExport.h"

// Markups VTKWidgets includes
#include "vtkSlicerMarkupsWidgetRepresentation3D.h"

// VTK includes
#include <vtkSmartPointer.h>

//------------------------------------------------------------------------------
class vtkActor;
class vtkLineSource;
class vtkPoints;
class vtkPolyData;
class vtkPolyDataMapper;

/**
 * @class   vtkSlicerEllipseRepresentation3D
 * @brief   Default representation for the Ellipse widget in 3D views.
 *
 * Renders an ellipse outline built from the node's center and its 2 conjugate
 * semi-diameter vectors and Normal (captured by vtkSlicerEllipseWidget from the
 * view the ellipse was placed in), plus 2 axis lines from the center to each
 * conjugate point, in addition to the generic control point glyphs already
 * rendered by the base representation.
 */
class VTK_SLICER_ELLIPSE_MODULE_VTKWIDGETS_EXPORT vtkSlicerEllipseRepresentation3D : public vtkSlicerMarkupsWidgetRepresentation3D
{
public:
  static vtkSlicerEllipseRepresentation3D* New();
  vtkTypeMacro(vtkSlicerEllipseRepresentation3D, vtkSlicerMarkupsWidgetRepresentation3D);
  void PrintSelf(ostream& os, vtkIndent indent) override;

  void UpdateFromMRML(vtkMRMLNode* caller, unsigned long event, void* callData = nullptr) override;

  /// Methods to make this class behave as a vtkProp.
  void GetActors(vtkPropCollection*) override;
  void ReleaseGraphicsResources(vtkWindow*) override;
  int RenderOverlay(vtkViewport* viewport) override;
  int RenderOpaqueGeometry(vtkViewport* viewport) override;
  int RenderTranslucentPolygonalGeometry(vtkViewport* viewport) override;
  vtkTypeBool HasTranslucentPolygonalGeometry() override;

protected:
  vtkSlicerEllipseRepresentation3D();
  ~vtkSlicerEllipseRepresentation3D() override;

  void BuildEllipseGeometry();

  enum
  {
    EllipseResolution = 64
  };

  vtkSmartPointer<vtkPoints> EllipseWorldPoints;
  vtkSmartPointer<vtkPolyData> EllipsePolyData;
  vtkSmartPointer<vtkPolyDataMapper> EllipseMapper;
  vtkSmartPointer<vtkActor> EllipseActor;

  vtkSmartPointer<vtkLineSource> Axis1Source;
  vtkSmartPointer<vtkPolyDataMapper> Axis1Mapper;
  vtkSmartPointer<vtkActor> Axis1Actor;

  vtkSmartPointer<vtkLineSource> Axis2Source;
  vtkSmartPointer<vtkPolyDataMapper> Axis2Mapper;
  vtkSmartPointer<vtkActor> Axis2Actor;

private:
  vtkSlicerEllipseRepresentation3D(const vtkSlicerEllipseRepresentation3D&) = delete;
  void operator=(const vtkSlicerEllipseRepresentation3D&) = delete;
};

#endif
